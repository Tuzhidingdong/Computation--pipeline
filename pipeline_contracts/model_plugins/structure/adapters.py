"""ASE/pymatgen/RDKit structure adapters and explicit model-plugin routing."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import shutil
from typing import Any, Mapping

from pipeline_contracts.cluster_scale import (
    DEFAULT_NEAREST_NEIGHBOR_DISTANCE_TOLERANCE_ANGSTROM,
    nearest_neighbor_scale_validation_report,
    resolve_ase_lattice_constant_angstrom,
    resolve_ase_nearest_neighbor_distance_angstrom,
)
from pipeline_contracts.interatomic_distance import (
    DEFAULT_MIN_INTERATOMIC_DISTANCE_ANGSTROM,
    minimum_interatomic_distance_report,
    format_interatomic_distance_violations,
)

from .core import (
    PLUGIN_SCHEMA_VERSION,
    artifact_record,
    ase_structure_mapping,
    atoms_from_mapping,
    decision_result,
    dependency_version,
    read_ase_source,
    sha256_file,
    write_json,
)


def _win_long_path(path: str | Path) -> str | Path:
    """Windows MAX_PATH-safe spelling of an already validated absolute path."""
    if os.name != "nt":
        return path
    raw = os.path.abspath(str(path))
    if len(raw) >= 240 and not raw.startswith(("\\\\?\\", "\\\\.\\")):
        if raw.startswith("\\\\"):
            return "\\\\?\\UNC\\" + raw[2:]
        return "\\\\?\\" + raw
    return path




def _fragment_first_operation_descriptors() -> list[dict[str, Any]]:
    """Operation declarations owned by the existing structure plugin route.

    These are planning contracts only. They deliberately remain PLANNABLE_ONLY
    until an adapter, licensed dependency, platform and scope-specific validation
    are registered and verified on the integration baseline.
    """
    rows = [
        ("discover_standard_structure_sources", "source_discovery", "cod_source_discovery",
         "COD bounded structure discovery", ["source_search_evidence"], "source_artifact_refs", "artifact_reference_collection",
         "application/vnd.pipeline.artifact-reference-collection+json",
         "COD discovery callable is integrated; Data_analysis Artifact registration/read-back and independent source validation remain unverified.",
         ["COD REST API"]),
        ("resolve_source_artifacts", "source_artifact_resolution", "data_analysis_ase_source_resolver",
         "Data_analysis Artifact API + ASE", ["source_artifact_refs"], "resolved_sources", "structure_collection",
         "application/vnd.pipeline.structure-collection+json",
         "The Artifact resolver and verified structure read-back are not yet wired into the ModelRecipe DAG executor.",
         ["Data_analysis Artifact API", "ASE"]),
        ("extract_source_fragments", "fragment_extraction", "molsimplify_fragment_adapter",
         "molSimplify fragment extraction adapter", ["resolved_sources"], "fragments", "fragment_collection",
         "application/vnd.pipeline.fragment-collection+json",
         "molSimplify extraction and stable source-atom/anchor/donor provenance are not yet integrated.",
         ["molSimplify"]),
        ("assemble_fragment_topology", "fragment_assembly", "stk_fragment_topology_adapter",
         "stk BuildingBlock / TopologyGraph adapter", ["fragments"], "assembled_seeds", "structure_collection",
         "application/vnd.pipeline.structure-collection+json",
         "The #84 STK Builder and #86 fragment adapter are routed through the existing Registry; source FragmentRecord custody and independent topology validation remain unverified.",
         ["stk"]),
        ("generate_multi_start_configurations", "initial_configuration_search", "deterministic_multi_start_adapter",
         "deterministic placement ensemble adapter", ["assembled_seeds"], "placements", "placement_ensemble",
         "application/vnd.pipeline.placement-ensemble+json",
         "The #86 deterministic placement callable is registered; scope-specific applicability, bounded operation limits and independent placement validation remain unverified.",
         []),
        ("audit_declared_invariants", "invariant_contract", "structure_invariant_auditor",
         "declared topology/geometry invariant auditor", ["assembled_seeds"], "invariant_contract", "invariant_contract",
         "application/vnd.pipeline.invariant-contract+json",
         "A reusable independent invariant-audit adapter is not registered on this base.",
         []),
        ("run_constrained_global_exploration", "global_geometry_search", "ase_constrained_global_search",
         "ASE MinimaHopping / BasinHopping adapter", ["placements", "invariant_contract"],
         "exploration_candidates", "structure_collection", "application/vnd.pipeline.structure-collection+json",
         "ASE search integration and an applicable physical calculator/constraint validation are not verified for the requested coordination chemistry.",
         ["ASE", "compatible physical calculator"]),
        ("optimize_local_geometry", "geometry_optimization", "ase_calculator_geometry_optimizer",
         "ASE local optimizer + compatible calculator adapter", ["exploration_candidates"],
         "optimized_candidates", "structure_collection", "application/vnd.pipeline.structure-collection+json",
         "No compatible, scope-verified calculator adapter is registered for this generic coordination-complex route.",
         ["ASE", "compatible physical calculator"]),
        ("validate_candidate_geometry", "geometry_validation", "independent_geometry_validator",
         "independent geometry validator", ["optimized_candidates"], "geometry_reports", "validation_report_collection",
         "application/vnd.pipeline.validation-report-collection+json",
         "The generic per-candidate geometry validator is not registered on this base.",
         []),
        ("validate_candidate_topology", "topology_validation", "independent_topology_validator",
         "coordination graph validator", ["optimized_candidates"], "topology_reports", "validation_report_collection",
         "application/vnd.pipeline.validation-report-collection+json",
         "The generic topology validator that checks declared coordination edges and atom provenance is not registered on this base.",
         []),
        ("cluster_topology_consistent_candidates", "candidate_clustering", "topology_aware_candidate_clusterer",
         "topology-aware graph / aligned-geometry clusterer", ["geometry_reports", "topology_reports", "optimized_candidates"],
         "candidate_clusters", "candidate_cluster_collection", "application/vnd.pipeline.candidate-cluster-collection+json",
         "No registered topology-aware duplicate clustering operation is available on this base.",
         []),
        ("package_review_candidates", "candidate_packaging", "existing_review_candidate_adapter",
         "existing Review / Approval lifecycle adapter", ["candidate_clusters"], "review_packages", "review_candidate_package_collection",
         "application/vnd.pipeline.review-candidate-package-collection+json",
         "The existing project-specific Review/Approval lifecycle has no verified generic ModelRecipe package adapter on this base.",
         ["existing Review / Approval lifecycle"]),
    ]
    required_limit_fields = {
        "discover_standard_structure_sources": ["max_records"],
        "resolve_source_artifacts": ["max_sources"],
        "extract_source_fragments": ["max_fragments"],
        "assemble_fragment_topology": ["max_seed_candidates"],
        "generate_multi_start_configurations": ["max_placements"],
        "audit_declared_invariants": ["max_constraints"],
        "run_constrained_global_exploration": ["max_candidates", "max_iterations"],
        "optimize_local_geometry": ["max_candidates", "max_steps"],
        "validate_candidate_geometry": ["max_candidates"],
        "validate_candidate_topology": ["max_candidates"],
        "cluster_topology_consistent_candidates": ["max_candidates"],
        "package_review_candidates": ["max_candidates"],
    }
    validator_operations = {
        "discover_standard_structure_sources": "validate_source_evidence",
        "resolve_source_artifacts": "validate_source_structure_provenance",
        "extract_source_fragments": "validate_fragment_atom_provenance",
        "assemble_fragment_topology": "validate_coordination_topology",
        "generate_multi_start_configurations": "validate_initial_placement_constraints",
        "audit_declared_invariants": "validate_invariant_contract",
        "run_constrained_global_exploration": "validate_global_search_receipt",
        "optimize_local_geometry": "validate_optimization_receipt",
        "validate_candidate_geometry": "validate_geometry_report_lineage",
        "validate_candidate_topology": "validate_topology_report_lineage",
        "cluster_topology_consistent_candidates": "validate_cluster_provenance",
        "package_review_candidates": "validate_review_candidate_package",
    }
    input_types = {
        "source_search_evidence": "source_evidence_ref",
        "source_artifact_refs": "registered_artifact_reference",
        "resolved_sources": "structure_collection",
        "fragments": "fragment_collection",
        "assembled_seeds": "structure_collection",
        "placements": "placement_ensemble",
        "invariant_contract": "invariant_contract",
        "exploration_candidates": "structure_collection",
        "optimized_candidates": "structure_collection",
        "geometry_reports": "validation_report_collection",
        "topology_reports": "validation_report_collection",
        "candidate_clusters": "candidate_cluster_collection",
        "energy_evaluations": "energy_evaluation_collection",
    }
    provenance_requirements = {
        "discover_standard_structure_sources": [
            "source_evidence_ref_ids", "query_filter_value_sha256",
            "source_database_record_id", "source_artifact_sha256",
        ],
        "resolve_source_artifacts": [
            "source_artifact_object_id", "source_artifact_sha256",
            "parser_name_version", "normalized_structure_sha256",
            "readback_validation_report_sha256", "atom_inventory",
        ],
        "extract_source_fragments": [
            "source_artifact_object_id", "source_artifact_sha256",
            "source_atom_ids", "fragment_atom_ids", "source_to_fragment_atom_id_map",
            "anchor_atom_ids", "donor_atom_ids", "fragment_internal_connectivity",
            "fragment_graph_sha256",
        ],
        "assemble_fragment_topology": [
            "parent_fragment_ids", "source_to_assembled_atom_id_maps",
            "preserved_fragment_internal_edges", "approved_coordination_edges",
            "anchor_atom_ids", "donor_atom_ids", "assembly_transform_ids",
            "assembled_graph_sha256",
        ],
        "generate_multi_start_configurations": [
            "parent_seed_id", "placement_id", "recipe_sha256", "deterministic_random_seed",
            "rigid_body_transform", "preserved_constraints_sha256", "output_structure_sha256",
        ],
        "audit_declared_invariants": [
            "input_structure_sha256", "invariant_policy_ref", "invariant_ids",
            "validator_version", "per_invariant_results", "audit_receipt_sha256",
        ],
        "run_constrained_global_exploration": [
            "input_ensemble_sha256", "search_algorithm_version", "deterministic_random_seed",
            "max_candidates", "max_iterations", "calculator_capability_ref",
            "constraint_set_sha256", "search_receipt_sha256",
        ],
        "optimize_local_geometry": [
            "input_structure_sha256", "output_structure_sha256",
            "calculator_capability_ref", "method_fingerprint_sha256",
            "charge", "multiplicity", "convergence_status", "optimization_receipt_sha256",
        ],
        "validate_candidate_geometry": [
            "input_structure_sha256", "validator_id_version",
            "geometry_check_ids", "per_check_results", "violations",
            "validation_report_sha256",
        ],
        "validate_candidate_topology": [
            "input_structure_sha256", "expected_graph_sha256", "candidate_graph_sha256",
            "source_to_candidate_atom_id_map", "expected_coordination_edges",
            "observed_coordination_edges", "validation_report_sha256",
        ],
        "cluster_topology_consistent_candidates": [
            "candidate_structure_sha256s", "canonical_graph_hashes",
            "geometry_alignment_method", "geometry_similarity_threshold",
            "cluster_assignments", "retained_candidate_ids", "clustering_receipt_sha256",
        ],
        "package_review_candidates": [
            "recipe_sha256", "candidate_ids", "source_artifact_sha256s",
            "construction_receipt_sha256s", "validation_report_sha256s",
            "candidate_approval_status", "review_package_sha256",
        ],
    }
    descriptors: list[dict[str, Any]] = []
    for operation_id, operation_type, provider_id, provider, inputs, output_name, data_type, format_id, reason, dependencies in rows:
        validator_operation_id = validator_operations[operation_id]
        descriptors.append({
            "schema_version": "1.0.0",
            "capability_id": f"structure.fragment_first.{operation_id}",
            "capability_version": "1.0.0",
            "operation_id": operation_id,
            "operation_version": "1.0.0",
            "operation_type": operation_type,
            "provider_id": provider_id,
            "provider": provider,
            "model_families": ["COORDINATION_COMPLEX"],
            "supported_elements": {"status": "NOT_ASSESSED", "elements": []},
            "geometry_types": [],
            "geometry_applicability_status": "NOT_ASSESSED",
            "platform_applicability_status": "NOT_ASSESSED",
            "input_contract": [
                {
                    "input_name": name,
                    "data_type": input_types[name],
                    "accepted_data_types": (
                        ["registered_artifact_reference", "artifact_reference_collection"]
                        if name == "source_artifact_refs" else [input_types[name]]
                    ),
                    "required": True,
                }
                for name in inputs
            ],
            "output_contract": [{
                "output_name": output_name,
                "data_type": data_type,
                "format_id": format_id,
                "schema_version": "1.0.0",
                "validator_operation_id": validator_operation_id,
                "validator_status": (
                    "VERIFIED" if validator_operation_id in {
                        "validate_source_structure_provenance",
                        "validate_fragment_atom_provenance",
                        "validate_coordination_topology",
                        "validate_geometry_report_lineage",
                        "validate_topology_report_lineage",
                    } else "NOT_REGISTERED"
                ),
                "provenance_requirements": provenance_requirements[operation_id],
            }],
            "dependencies": [
                {"name": item, "version": "unknown", "required": True, "status": "NOT_VERIFIED"}
                for item in dependencies
            ],
            "source_evidence_refs": [],
            "source_evidence_status": "NOT_PINNED",
            "license_status": "NOT_VERIFIED",
            "applicability_status": "NOT_ASSESSED",
            "platforms": ["NOT_ASSESSED"],
            "invariants": [],
            "limits": {"status": "NOT_DECLARED; operation is not executable"},
            "required_limit_fields": required_limit_fields[operation_id],
            "known_failure_modes": ["PROVIDER_NOT_INTEGRATED", "SCOPE_NOT_VERIFIED"],
            "integration_status": "PLANNABLE_ONLY",
            "execution_status": "PLANNABLE_ONLY",
            "reason": reason,
        })
    descriptors.append({
        "schema_version": "1.0.0",
        "capability_id": "structure.fragment_first.evaluate_physical_energy",
        "capability_version": "1.0.0",
        "operation_id": "evaluate_physical_energy",
        "operation_version": "1.0.0",
        "operation_type": "energy_evaluation",
        "provider_id": "unresolved_physical_calculator",
        "provider": "No registered applicable calculator",
        "model_families": ["COORDINATION_COMPLEX"],
        "supported_elements": {"status": "NOT_ASSESSED", "elements": []},
        "geometry_types": [],
        "geometry_applicability_status": "NOT_ASSESSED",
        "platform_applicability_status": "NOT_ASSESSED",
        "input_contract": [
            {"input_name": "optimized_candidates", "data_type": "structure_collection", "required": True},
            {"input_name": "geometry_reports", "data_type": "validation_report_collection", "required": True},
            {"input_name": "topology_reports", "data_type": "validation_report_collection", "required": True},
            {"input_name": "method_electronic_state_evidence", "data_type": "source_evidence_ref", "accepted_data_types": ["source_evidence_ref"], "required": True},
        ],
        "output_contract": [{
            "output_name": "energy_evaluations",
            "data_type": "energy_evaluation_collection",
            "format_id": "application/vnd.pipeline.energy-evaluation-collection+json",
            "schema_version": "1.0.0",
            "validator_operation_id": "validate_energy_evaluation_receipt",
            "validator_status": "NOT_REGISTERED",
            "provenance_requirements": [
                "input_structure_sha256", "calculator_capability_ref",
                "calculator_version", "method_fingerprint_sha256", "charge", "multiplicity",
                "energy_value", "energy_unit", "convergence_status",
                "calculation_receipt_sha256",
            ],
        }],
        "dependencies": [{"name": "scope-verified calculator", "version": "unknown", "required": True, "status": "NOT_VERIFIED"}],
        "source_evidence_refs": [],
        "source_evidence_status": "NOT_PINNED",
        "license_status": "NOT_VERIFIED",
        "applicability_status": "NOT_ASSESSED",
        "platforms": ["NOT_ASSESSED"],
        "invariants": [],
        "limits": {"status": "NOT_DECLARED"},
        "known_failure_modes": ["NO_VERIFIED_CALCULATOR"],
        "integration_status": "NOT_REGISTERED",
        "execution_status": "UNAVAILABLE",
        "reason": "No physical calculator is verified for the requested system/method/environment; energy evaluation and energy ranking are not scheduled.",
    })
    return descriptors


def _finite_cluster_operation_descriptors() -> list[dict[str, Any]]:
    """Data-driven ASE finite-cluster construction and independent validation contracts."""
    try:
        from ase.data import chemical_symbols
        elements = [symbol for symbol in chemical_symbols if isinstance(symbol, str) and symbol]
        element_status = "VERIFIED"
    except Exception:
        elements = []
        element_status = "NOT_ASSESSED"

    parameter_schema = {
        "type": "object",
        "required": ["shape", "composition", "vacuum_padding_per_side_angstrom"],
        "properties": {
            "shape": {"enum": ["icosahedron", "decahedron", "octahedron", "cuboctahedron", "wulff"]},
            "composition": {"type": "object", "minProperties": 1, "additionalProperties": {"type": "integer", "minimum": 1}},
            "element": {"type": "string", "minLength": 1},
            "lattice_constant_angstrom": {"type": "number", "exclusiveMinimum": 0},
            "nearest_neighbor_distance_angstrom": {"type": "number", "exclusiveMinimum": 0},
            "lattice_structure": {"enum": ["fcc", "bcc", "sc"]},
            "vacuum_padding_per_side_angstrom": {"type": "number", "minimum": 0},
            "number_of_shells": {"type": "integer", "minimum": 1},
            "noshells": {"type": "integer", "minimum": 1},
            "layers": {"type": "integer", "minimum": 1},
            "p": {"type": "integer", "minimum": 1},
            "q": {"type": "integer", "minimum": 1},
            "r": {"type": "integer", "minimum": 0},
            "length": {"type": "integer", "minimum": 1},
            "cutoff": {"type": "integer", "minimum": 0},
            "surfaces": {"type": "array", "minItems": 1},
            "surface_energies_ev_angstrom2": {"type": "array", "minItems": 1, "items": {"type": "number", "exclusiveMinimum": 0}},
            "target_atom_count": {"type": "integer", "minimum": 1},
            "rounding": {"enum": ["closest", "above", "below"]},
            "alloy_site_ordering": {"type": "array", "items": {"type": "string", "minLength": 1}},
            "alloy_ordering_method": {"enum": ["RANDOM_SEEDED"]},
            "random_seed": {"type": "integer", "minimum": 0},
        },
        "additionalProperties": False,
        "allOf": [
            {"anyOf": [
                {"required": ["lattice_constant_angstrom"]},
                {"required": ["nearest_neighbor_distance_angstrom", "lattice_structure"]},
            ]},
            {"if": {"properties": {"shape": {"const": "icosahedron"}}, "required": ["shape"]},
             "then": {"anyOf": [
                 {"required": ["number_of_shells"]},
                 {"required": ["noshells"]},
                 {"required": ["layers"]},
             ]}},
            {"if": {"properties": {"shape": {"const": "decahedron"}}, "required": ["shape"]},
             "then": {"required": ["p", "q", "r"]}},
            {"if": {"properties": {"shape": {"const": "octahedron"}}, "required": ["shape"]},
             "then": {"required": ["length", "cutoff"]}},
            {"if": {"properties": {"shape": {"const": "cuboctahedron"}}, "required": ["shape"]},
             "then": {"required": ["length", "cutoff"]}},
            {"if": {"properties": {"shape": {"const": "wulff"}}, "required": ["shape"]},
             "then": {"required": ["surfaces", "surface_energies_ev_angstrom2", "target_atom_count", "lattice_structure", "rounding"]}},
            {"if": {"properties": {"composition": {"minProperties": 2}}, "required": ["composition"]},
             "then": {"anyOf": [
                 {"required": ["alloy_site_ordering"]},
                 {"required": ["alloy_ordering_method", "random_seed"]},
             ]}},
            {"if": {"properties": {"alloy_ordering_method": {"const": "RANDOM_SEEDED"}}, "required": ["alloy_ordering_method"]},
             "then": {"required": ["random_seed"]}},
        ],
    }
    geometry_types = ["icosahedron", "decahedron", "octahedron", "cuboctahedron", "wulff"]
    descriptors = [
        {
            # Planning-only candidate enumeration. The Planner discovers a
            # versioned enumerator through the existing registry facade instead
            # of hardcoding an algorithm. This declaration is deliberately
            # generic (any ASE element, any valid composition, every declared
            # geometry) and never materializes coordinates or grants approval.
            "schema_version": "1.0.0",
            "capability_id": "structure.finite_cluster.ase_candidate_enumerator",
            "capability_version": "1.0.0",
            "operation_id": "enumerate_ase_cluster_candidates",
            "operation_version": "1.0.0",
            "operation_type": "geometry_candidate_enumeration",
            "provider_id": "ase_finite_cluster_candidate_enumerator",
            "provider": "Generic ASE finite-cluster geometry candidate enumeration engine",
            "model_families": ["FINITE_CLUSTER"],
            "supported_elements": {"status": element_status, "elements": elements},
            "geometry_types": geometry_types,
            "geometry_applicability_status": element_status,
            "platform_applicability_status": "VERIFIED",
            "parameter_schema": {
                "type": "object",
                "required": ["composition", "shape"],
                "properties": {
                    "composition": {"type": "object", "minProperties": 1},
                    "shape": {"enum": geometry_types},
                },
                "additionalProperties": False,
            },
            "input_contract": [{
                "input_name": "cluster_formula_evidence",
                "data_type": "source_evidence_ref",
                "accepted_data_types": ["source_evidence_ref"],
                "required": True,
            }],
            "output_contract": [{
                "output_name": "geometry_candidate_set",
                "data_type": "finite_cluster_candidate_set",
                "format_id": "application/vnd.pipeline.finite-cluster-candidate-set+json",
                "schema_version": "finite_cluster_candidate_set/1.0.0",
                "validator_operation_id": "validate_finite_cluster_candidate_set",
                "validator_status": "VERIFIED",
                "provenance_requirements": [
                    "composition_source_sha256", "composition_evidence_id",
                    "ase_version", "constructor_parameters", "actual_atom_count",
                    "candidate_sha256", "candidate_set_sha256",
                ],
            }],
            "dependencies": [{"name": "ASE", "version": "runtime", "required": True, "status": element_status}],
            "source_evidence_refs": [],
            "source_evidence_status": "EVIDENCE_OR_EXPLICIT_OWNER_APPROVAL_REQUIRED",
            "license_status": "VERIFIED",
            "applicability_status": "VERIFIED_FOR_SCOPE" if element_status == "VERIFIED" else "NOT_ASSESSED",
            "platforms": ["linux", "win32", "darwin"],
            "invariants": [
                "NO_AUTO_SELECTION", "NO_COORDINATES_MATERIALIZED",
                "EXPLICIT_COMPOSITION_AND_GEOMETRY", "NO_SCIENTIFIC_APPROVAL",
            ],
            "limits": {"status": "BOUNDED_BY_FINITE_CLUSTER_CANDIDATE_SET_LIMITS"},
            "required_limit_fields": ["max_target_atoms", "max_candidates", "max_constructor_calls"],
            "known_failure_modes": ["FORMULA_EVIDENCE_MISSING", "ALLOY_ORDERING_UNRESOLVED", "GEOMETRY_PARAMETERS_INVALID"],
            "integration_status": "PLANNABLE_ONLY",
            "execution_status": "PLANNABLE_ONLY",
            "reason": "Generic geometry candidate enumeration is integrated for planning only. No geometry is selected, no coordinates are materialized and no scientific approval is implied.",
        },
        {
            "schema_version": "1.0.0",
            "capability_id": "structure.finite_cluster.ase_builder",
            "capability_version": "2.0.0",
            "operation_id": "build_finite_metal_cluster",
            "operation_version": "2.0.0",
            "operation_type": "structure_construction",
            "provider_id": "ase_finite_metal_cluster",
            "provider": "Registered ASE native cluster constructors with explicit unary/alloy ordering parameters",
            "model_families": ["FINITE_CLUSTER"],
            "supported_elements": {"status": element_status, "elements": elements},
            "geometry_types": geometry_types,
            "geometry_applicability_status": element_status,
            "platform_applicability_status": "VERIFIED",
            "parameter_schema": parameter_schema,
            "input_contract": [
                {"input_name": "model_recipe", "data_type": "model_recipe", "accepted_data_types": ["model_recipe"], "required": True},
                {"input_name": "owner_decision_records", "data_type": "owner_decision_record_collection", "accepted_data_types": ["owner_decision_record_collection"], "required": True},
                {"input_name": "project_run_binding", "data_type": "project_run_binding", "accepted_data_types": ["project_run_binding"], "required": True},
            ],
            "output_contract": [{
                "output_name": "candidate_structure",
                "data_type": "structure_candidate",
                "format_id": "application/vnd.pipeline.structure-candidate+extxyz",
                "schema_version": "1.0.0",
                "validator_operation_id": "validate_finite_cluster_build_readback",
                "validator_status": "VERIFIED",
                "provenance_requirements": [
                    "model_recipe_sha256", "owner_decision_record_ids",
                    "owner_decision_record_sha256s", "constructor_parameters",
                    "composition_readback", "actual_atom_count",
                    "output_structure_sha256", "independent_validation_receipt",
                ],
            }],
            "validation_receipt_contract": {
                "operation_id": "validate_finite_cluster_build_readback",
                "data_type": "validation_report",
                "format_id": "application/vnd.pipeline.structure-validation-report+json",
                "schema_version": "StructureValidationReport/1.0.0",
            },
            "dependencies": [{"name": "ASE", "version": "runtime", "required": True, "status": element_status}],
            "source_evidence_refs": [],
            "source_evidence_status": "EVIDENCE_OR_EXPLICIT_OWNER_APPROVAL_REQUIRED",
            "license_status": "VERIFIED",
            "applicability_status": "VERIFIED_FOR_SCOPE" if element_status == "VERIFIED" else "NOT_ASSESSED",
            "platforms": ["linux", "win32", "darwin"],
            "invariants": [
                "EXACT_COMPOSITION_READBACK", "EXPLICIT_GEOMETRY_AND_SIZE",
                "EXPLICIT_ALLOY_SITE_ORDERING", "PBC_FALSE", "FINITE_COORDINATES",
                "NO_RELAXATION", "NO_SCIENTIFIC_APPROVAL",
            ],
            "limits": {"output_format": "extxyz", "readback_coordinate_tolerance_angstrom": 1e-8},
            "required_limit_fields": [],
            "known_failure_modes": [
                "OWNER_CONSTRUCTION_DECISION_MISSING", "COMPOSITION_INVALID",
                "ALLOY_ORDERING_UNRESOLVED", "GEOMETRY_PARAMETERS_INVALID",
                "OUTPUT_SHA_MISMATCH", "READBACK_MISMATCH",
            ],
            "integration_status": "VERIFIED_FOR_SCOPE" if element_status == "VERIFIED" else "NOT_REGISTERED",
            "execution_status": "AVAILABLE" if element_status == "VERIFIED" else "UNAVAILABLE",
            "reason": "Geometry and atom occupancy are supplied as explicit, audited parameters; the Builder does not infer composition, site ordering, physical validity or scientific approval.",
        },
        {
            "schema_version": "1.0.0",
            "capability_id": "structure.finite_cluster.ase_generic_build_readback_validator",
            "capability_version": "1.0.0",
            "operation_id": "validate_finite_metal_cluster_readback",
            "operation_version": "1.0.0",
            "operation_type": "independent_validation",
            "provider_id": "ase_generic_extxyz_readback",
            "provider": "ASE independent exact-byte extxyz composition and geometry read-back",
            "model_families": ["FINITE_CLUSTER"],
            "supported_elements": {"status": element_status, "elements": elements},
            "supported_compositions": [],
            "composition_scope_policy": "ANY_VALID_COMPOSITION",
            "composition_applicability_status": "VERIFIED_FOR_SCOPE",
            "geometry_types": geometry_types,
            "geometry_applicability_status": "VERIFIED_FOR_SCOPE",
            "platform_applicability_status": "VERIFIED",
            "input_contract": [
                {"input_name": "output_record", "data_type": "builder_output_record", "accepted_data_types": ["builder_output_record"], "required": True},
                {"input_name": "expected_composition", "data_type": "element_count_mapping", "accepted_data_types": ["element_count_mapping"], "required": True}
            ],
            "output_contract": [
                {
                    "output_name": "validation_receipt",
                    "data_type": "validation_report",
                    "format_id": "application/vnd.pipeline.structure-validation-report+json",
                    "schema_version": "StructureValidationReport/1.0.0",
                    "validator_operation_id": "validate_finite_metal_cluster_readback",
                    "validator_status": "VERIFIED",
                    "provenance_requirements": [
                        "output_sha256",
                        "output_size_bytes",
                        "frame_count",
                        "atom_count",
                        "composition",
                        "coordinates_finite",
                        "cell_finite",
                        "pbc",
                        "scientific_approval"
                    ]
                }
            ],
            "dependencies": [
                {"name": "ASE", "version": "3.30.0", "required": True, "status": "VERIFIED"}
            ],
            "source_evidence_refs": [],
            "source_evidence_status": "CALLER_DECLARED_EXPECTED_COMPOSITION",
            "license_status": "VERIFIED",
            "applicability_status": "VERIFIED_FOR_SCOPE",
            "platforms": ["linux", "win32", "darwin"],
            "invariants": [
                "EXACT_OUTPUT_SHA256",
                "EXACT_OUTPUT_SIZE",
                "EXACTLY_ONE_EXTXYZ_FRAME",
                "EXACT_UNARY_COMPOSITION",
                "FINITE_COORDINATES_AND_CELL",
                "NON_PERIODIC_BOUNDARY",
                "NO_SCIENTIFIC_APPROVAL"
            ],
            "known_failure_modes": [
                "OUTPUT_SHA_MISMATCH",
                "OUTPUT_SIZE_MISMATCH",
                "MULTIPLE_OR_EMPTY_FRAMES",
                "COMPOSITION_MISMATCH",
                "NON_FINITE_COORDINATES",
                "PERIODIC_BOUNDARY",
                "ASE_UNAVAILABLE"
            ],
            "integration_status": "VERIFIED_FOR_SCOPE",
            "execution_status": "AVAILABLE",
            "reason": "Generic independent read-back of a source-pinned finite-cluster extxyz artifact. The Validator verifies bytes, one-frame serialization, exact caller-declared unary composition, finite coordinates/cell and non-periodic boundaries; it does not assess geometry family, topology, relaxation or scientific approval."
        },
        {
            "schema_version": "1.0.0",
            "capability_id": "structure.finite_cluster.ase_readback_validator",
            "capability_version": "2.0.0",
            "operation_id": "validate_finite_cluster_build_readback",
            "operation_version": "2.0.0",
            "operation_type": "independent_validation",
            "provider_id": "ase_extxyz_independent_readback",
            "provider": "Independent extxyz byte, SHA-256, composition, periodicity and coordinate read-back",
            "model_families": ["FINITE_CLUSTER"],
            "supported_elements": {"status": element_status, "elements": elements},
            "geometry_types": geometry_types,
            "geometry_applicability_status": element_status,
            "platform_applicability_status": "VERIFIED",
            "input_contract": [
                {"input_name": "output_record", "data_type": "builder_output_record", "accepted_data_types": ["builder_output_record"], "required": True},
                {"input_name": "expected_composition", "data_type": "element_count_mapping", "accepted_data_types": ["element_count_mapping"], "required": True},
                {"input_name": "owner_decision_records", "data_type": "owner_decision_record_collection", "accepted_data_types": ["owner_decision_record_collection"], "required": True},
                {"input_name": "project_run_binding", "data_type": "project_run_binding", "accepted_data_types": ["project_run_binding"], "required": True},
            ],
            "output_contract": [{
                "output_name": "validation_receipt",
                "data_type": "validation_report",
                "format_id": "application/vnd.pipeline.structure-validation-report+json",
                "schema_version": "StructureValidationReport/1.0.0",
                "validator_operation_id": "self",
                "validator_status": "VERIFIED",
                "provenance_requirements": [
                    "output_sha256", "expected_composition", "composition_readback",
                    "finite_coordinates", "pbc_false", "owner_decision_record_sha256s",
                    "report_sha256",
                ],
            }],
            "dependencies": [{"name": "ASE", "version": "runtime", "required": True, "status": element_status}],
            "source_evidence_refs": [],
            "source_evidence_status": "EVIDENCE_OR_EXPLICIT_OWNER_APPROVAL_REQUIRED",
            "license_status": "VERIFIED",
            "applicability_status": "VERIFIED_FOR_SCOPE" if element_status == "VERIFIED" else "NOT_ASSESSED",
            "platforms": ["linux", "win32", "darwin"],
            "invariants": ["REOPEN_EXACT_OUTPUT_BYTES", "RECOMPUTE_SHA256", "EXACT_COMPOSITION", "FINITE_COORDINATES", "PBC_FALSE", "OWNER_LINEAGE"],
            "limits": {"output_format": "extxyz"},
            "required_limit_fields": [],
            "known_failure_modes": ["OUTPUT_SHA_MISMATCH", "COMPOSITION_MISMATCH", "PBC_MISMATCH", "LINEAGE_MISMATCH"],
            "integration_status": "VERIFIED_FOR_SCOPE" if element_status == "VERIFIED" else "NOT_REGISTERED",
            "execution_status": "AVAILABLE" if element_status == "VERIFIED" else "UNAVAILABLE",
            "reason": "The validator reopens exact output bytes and independently verifies SHA-256, composition, coordinates and non-periodic boundary conditions.",
        },
    ]

    descriptors.append({
        "schema_version": "1.0.0",
        "capability_id": "structure.finite_cluster.selected_candidate_builder",
        "capability_version": "1.0.0",
        "operation_id": "build_selected_finite_cluster_candidate",
        "operation_version": "1.0.0",
        "operation_type": "selected_candidate_execution",
        "provider_id": "selected_finite_cluster_candidate_builder",
        "provider": "Generic selected-candidate ASE Builder dispatch with exact candidate, evidence and Owner selection lineage",
        "model_families": ["FINITE_CLUSTER"],
        "supported_elements": {"status": element_status, "elements": elements},
        "geometry_types": geometry_types,
        "geometry_applicability_status": element_status,
        "platform_applicability_status": "VERIFIED",
        "parameter_schema": {
            "type": "object",
            "required": ["build_request"],
            "properties": {"build_request": {"type": "object", "minProperties": 1}},
            "additionalProperties": False,
        },
        "input_contract": [{
            "input_name": "build_request",
            "data_type": "selected_finite_cluster_parameter_build_request",
            "accepted_data_types": ["selected_finite_cluster_parameter_build_request"],
            "required": True,
        }],
        "output_contract": [{
            "output_name": "candidate_structure",
            "data_type": "structure_candidate",
            "format_id": "application/vnd.pipeline.structure-candidate+extxyz",
            "schema_version": "1.0.0",
            "validator_operation_id": "validate_selected_finite_cluster_candidate_readback",
            "validator_status": "VERIFIED",
            "provenance_requirements": [
                "candidate_set_sha256", "selected_candidate_sha256",
                "owner_selection_decision_record_sha256",
                "source_evidence_refs", "output_structure_sha256",
                "independent_validation_receipt",
            ],
        }],
        "dependencies": [{"name": "ASE", "version": "runtime", "required": True, "status": element_status}],
        "source_evidence_refs": [],
        "source_evidence_status": "SAME_RUN_EVIDENCE_AND_OWNER_SELECTION_REQUIRED",
        "license_status": "VERIFIED",
        "applicability_status": "VERIFIED_FOR_SCOPE" if element_status == "VERIFIED" else "NOT_ASSESSED",
        "platforms": ["linux", "win32", "darwin"],
        "invariants": [
            "EXACT_CANDIDATE_SET_AND_SELECTED_CANDIDATE_SHA256",
            "OWNER_APPROVED_SELECTION_REQUIRED",
            "SOURCE_EVIDENCE_LINEAGE",
            "GENERIC_ASE_ELEMENT_AND_GEOMETRY_SCOPE",
            "NO_SCIENTIFIC_APPROVAL",
        ],
        "limits": {"output_format": "extxyz"},
        "required_limit_fields": [],
        "known_failure_modes": [
            "OWNER_SELECTION_MISSING", "CANDIDATE_SHA_MISMATCH",
            "SOURCE_EVIDENCE_MISSING", "GEOMETRY_PARAMETERS_INVALID",
            "OUTPUT_SHA_MISMATCH", "READBACK_MISMATCH",
        ],
        "integration_status": "VERIFIED_FOR_SCOPE" if element_status == "VERIFIED" else "NOT_ASSESSED",
        "execution_status": "AVAILABLE" if element_status == "VERIFIED" else "UNAVAILABLE",
        "reason": "Executes one already-selected and Owner-approved candidate. It does not rank or select candidates and does not impose a fixed element, composition, atom-count or geometry scope.",
    })

    descriptors.append({
        "schema_version": "1.0.0",
        "capability_id": "structure.finite_cluster.selected_candidate_readback",
        "capability_version": "1.0.0",
        "operation_id": "validate_selected_finite_cluster_candidate_readback",
        "operation_version": "1.0.0",
        "operation_type": "independent_validation",
        "provider_id": "selected_finite_cluster_independent_validator",
        "provider": "Independent read-back for exact selected-candidate bytes and Owner selection lineage",
        "model_families": ["FINITE_CLUSTER"],
        "supported_elements": {"status": element_status, "elements": elements},
        "geometry_types": geometry_types,
        "geometry_applicability_status": element_status,
        "platform_applicability_status": "VERIFIED",
        "input_contract": [
            {
                "input_name": "build_request",
                "data_type": "selected_finite_cluster_parameter_build_request",
                "accepted_data_types": ["selected_finite_cluster_parameter_build_request"],
                "required": True,
            },
            {
                "input_name": "output_record",
                "data_type": "builder_output_record",
                "accepted_data_types": ["builder_output_record"],
                "required": True,
            },
        ],
        "output_contract": [{
            "output_name": "validation_report",
            "data_type": "validation_report",
            "format_id": "application/vnd.pipeline.structure-validation-report+json",
            "schema_version": "1.0.0",
            "validator_operation_id": "self",
            "validator_status": "VERIFIED",
            "provenance_requirements": [
                "candidate_set_sha256", "selected_candidate_sha256",
                "owner_selection_decision_record_sha256",
                "output_sha256", "report_sha256",
            ],
        }],
        "dependencies": [{"name": "ASE", "version": "runtime", "required": True, "status": element_status}],
        "source_evidence_refs": [],
        "source_evidence_status": "SAME_RUN_EVIDENCE_AND_OWNER_SELECTION_REQUIRED",
        "license_status": "VERIFIED",
        "applicability_status": "VERIFIED_FOR_SCOPE" if element_status == "VERIFIED" else "NOT_ASSESSED",
        "platforms": ["linux", "win32", "darwin"],
        "invariants": [
            "REOPEN_EXACT_OUTPUT_BYTES", "RECOMPUTE_SHA256",
            "EXACT_CANDIDATE_AND_SELECTION_LINEAGE", "NO_SCIENTIFIC_APPROVAL",
        ],
        "limits": {"output_format": "extxyz"},
        "required_limit_fields": [],
        "known_failure_modes": ["OUTPUT_SHA_MISMATCH", "CANDIDATE_LINEAGE_MISMATCH", "READBACK_MISMATCH"],
        "integration_status": "VERIFIED_FOR_SCOPE" if element_status == "VERIFIED" else "NOT_ASSESSED",
        "execution_status": "AVAILABLE" if element_status == "VERIFIED" else "UNAVAILABLE",
        "reason": "Reopens the exact selected Builder output and verifies candidate bytes, composition, coordinate and Owner-selection lineage.",
    })
    return descriptors

def _molecule_conformer_operation_descriptor(*, rdkit_available: bool, ase_available: bool) -> dict[str, Any]:
    """Versioned ModelPlugin capability for the existing RDKit ETKDG callable."""
    available = rdkit_available and ase_available
    parameter_schema = {
        "type": "object", "required": ["smiles", "random_seed"],
        "properties": {
            "smiles": {"type": "string", "minLength": 1, "maxLength": 4096},
            "random_seed": {"type": "integer", "minimum": 1, "maximum": 2147483646},
            "optimize": {"type": "boolean"},
            "force_field": {"enum": ["MMFF94", "UFF"]},
        },
        "additionalProperties": False,
    }
    implementation_sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    parameter_sha = hashlib.sha256(json.dumps(
        parameter_schema, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()
    return {
        "schema_version": "1.0.0",
        "capability_id": "structure.molecule.rdkit_etkdg_conformer",
        "capability_version": "1.0.0",
        "operation_id": "build_molecule_conformer_from_smiles",
        "operation_version": "1.0.0",
        "operation_type": "structure_construction",
        "provider_id": "rdkit_etkdg_v3_ase_extxyz",
        "implementation_version": "1.0.0",
        "provider": "Existing RDKit ETKDGv3 + ASE extxyz via ModelPluginRegistry",
        "model_families": ["MOLECULE"],
        "supported_elements": {
            "status": "VERIFIED" if available else "NOT_ASSESSED",
            "elements": ["H", "B", "C", "N", "O", "F", "Si", "P", "S", "Cl", "Br", "I"],
        },
        "geometry_types": ["ETKDG_CONFORMER"],
        "geometry_applicability_status": "VERIFIED" if available else "NOT_ASSESSED",
        "platform_applicability_status": "VERIFIED" if available else "NOT_ASSESSED",
        "input_contract": [{
            "input_name": "smiles", "data_type": "molecular_identity_smiles",
            "accepted_data_types": ["molecular_identity_smiles"], "required": True,
        }],
        "output_contract": [{
            "output_name": "candidate_structure", "data_type": "structure_candidate",
            "format_id": "application/vnd.pipeline.structure-candidate+extxyz",
            "schema_version": "1.0.0",
            "validator_operation_id": "molecule_conformer_execution.ase_exact_byte_readback",
            "validator_status": "VERIFIED" if available else "NOT_REGISTERED",
            "provenance_requirements": [
                "confirmed_isomeric_smiles_sha256", "molecular_graph_identity_sha256",
                "builder_implementation_sha256", "parameter_schema_sha256", "random_seed",
                "seed_derivation", "output_sha256", "output_size_bytes", "independent_readback_report",
            ],
        }],
        "dependencies": [
            {"name": "rdkit", "version": "runtime", "required": True, "status": "VERIFIED" if rdkit_available else "NOT_VERIFIED"},
            {"name": "ase", "version": "runtime", "required": True, "status": "VERIFIED" if ase_available else "NOT_VERIFIED"},
        ],
        "source_evidence_refs": [], "source_evidence_status": "RUNTIME_TYPED_EVIDENCE_REFS_REQUIRED",
        "license_status": "VERIFIED",
        "applicability_status": "VERIFIED" if available else "NOT_ASSESSED",
        "platforms": ["linux", "win32", "darwin"],
        "invariants": [
            "CONFIRMED_ISOMERIC_SMILES_REQUIRED", "NO_FORMULA_ONLY_IDENTITY_INFERENCE",
            "EXACT_COMPOSITION", "DETERMINISTIC_RANDOM_SEED", "DEFAULT_OPTIMIZE_FALSE",
            "EXACT_OUTPUT_BYTE_READBACK", "FINITE_COORDINATES", "PBC_FALSE",
            "IDEALIZED_UNRELAXED_NOT_APPROVED",
        ],
        "limits": {"max_atoms": 512, "max_output_bytes": 10485760}, "required_limit_fields": [],
        "known_failure_modes": ["MOLECULAR_IDENTITY_AMBIGUOUS", "UNSUPPORTED_ELEMENT",
                                "COMPOSITION_MISMATCH", "BUILDER_UNAVAILABLE",
                                "OUTPUT_SHA_MISMATCH", "NON_PERIODIC_VALIDATION_FAILED"],
        "integration_status": "VERIFIED_FOR_SCOPE" if available else "NOT_REGISTERED",
        "execution_status": "AVAILABLE" if available else "UNAVAILABLE",
        "implementation_sha256": implementation_sha,
        "parameter_schema": parameter_schema, "parameter_schema_sha256": parameter_sha,
        "reason": "Existing RDKit ETKDGv3 operation is invoked only through ModelPluginRegistry; the execution adapter owns identity, seed, read-back and #258 registration."
                  if available else "RDKit and ASE are required for execution.",
    }


def plugin_routes() -> dict[str, dict[str, Any]]:
    """Return capability routes without silently substituting another algorithm."""
    import importlib.util
    ase_available = importlib.util.find_spec("ase") is not None
    rdkit_available = importlib.util.find_spec("rdkit") is not None
    pymatgen_available = importlib.util.find_spec("pymatgen") is not None
    structure_import = {
        "status": "AVAILABLE" if ase_available else "UNAVAILABLE",
        "operation_id": "load_structure_model",
        "provider_id": "ase_structure_loader",
        "identity_contract": "DataAnalysisArtifact ObjectRef + exact source SHA-256",
    }
    return {
        "finite metal cluster": {
            "status": "SUPPORTED" if ase_available else "UNSUPPORTED",
            "plugin_id": "ase_finite_metal_cluster",
            "provider": "Registered ASE native cluster constructors with explicit unary/alloy ordering parameters",
            "entrypoint": "build_finite_metal_cluster",
            "builder_operation_id": "build_finite_metal_cluster",
            "parameter_fields": [
                "shape", "composition", "expected_composition", "element",
                "lattice_constant_angstrom", "nearest_neighbor_distance_angstrom",
                "lattice_structure", "vacuum_padding_per_side_angstrom", "vacuum_angstrom",
                "number_of_shells", "noshells", "layers", "p", "q", "r", "length", "cutoff",
                "surfaces", "surface_energies_ev_angstrom2", "target_atom_count", "rounding",
                "alloy_site_ordering", "alloy_ordering_method", "random_seed",
            ],
            "required_parameters": ["shape", "composition", "vacuum_padding_per_side_angstrom"],
            "structure_import": dict(structure_import),
            "dependencies": ["ase>=3.23"],
            "reason": None if ase_available else "ASE is not installed.",
            "operations": _finite_cluster_operation_descriptors(),
        },
        "molecule/conformer": {
            "status": "SUPPORTED" if rdkit_available and ase_available else "UNSUPPORTED",
            "capability_id": "structure.molecule.rdkit_etkdg_conformer",
            "capability_version": "1.0.0",
            "operation_version": "1.0.0",
            "provider_id": "rdkit_etkdg_v3_ase_extxyz",
            "plugin_id": "rdkit_conformer",
            "provider": "RDKit ETKDG + ASE I/O",
            "entrypoint": "build_molecule_conformer_from_smiles",
            "builder_operation_id": "build_molecule_conformer_from_smiles",
            "parameter_fields": ["smiles", "random_seed", "optimize", "force_field"],
            "required_parameters": ["smiles"],
            "structure_import": dict(structure_import),
            "dependencies": ["rdkit", "ase"],
            "operations": [_molecule_conformer_operation_descriptor(rdkit_available=rdkit_available, ase_available=ase_available)],
        },
        "crystal/supercell": {
            "status": "SUPPORTED" if pymatgen_available and ase_available else "UNSUPPORTED",
            "plugin_id": "pymatgen_supercell",
            "provider": "pymatgen Structure.make_supercell + ASE adapter",
            "entrypoint": "build_supercell",
            "builder_operation_id": "build_supercell",
            "parameter_fields": ["source_artifact_ref", "supercell_matrix"],
            "required_parameters": ["source_artifact_ref", "supercell_matrix"],
            "structure_import": dict(structure_import),
            "dependencies": ["pymatgen", "ase"],
        },
        "slab/surface": {
            "status": "SUPPORTED" if pymatgen_available and ase_available else "UNSUPPORTED",
            "plugin_id": "pymatgen_slab_generator",
            "provider": "pymatgen SlabGenerator",
            "entrypoint": "generate_slabs",
            "builder_operation_id": "generate_slabs",
            "parameter_fields": [
                "source_artifact_ref", "miller_index", "min_slab_size_angstrom",
                "min_vacuum_size_angstrom", "center_slab", "primitive", "lll_reduce",
                "reorient_lattice", "symmetrically_distinct",
            ],
            "required_parameters": [
                "source_artifact_ref", "miller_index", "min_slab_size_angstrom",
                "min_vacuum_size_angstrom", "center_slab", "primitive", "lll_reduce",
                "reorient_lattice", "symmetrically_distinct",
            ],
            "structure_import": dict(structure_import),
            "dependencies": ["pymatgen", "ase"],
        },
        "adsorption": {
            "status": "SUPPORTED" if pymatgen_available and ase_available else "UNSUPPORTED",
            "plugin_id": "pymatgen_adsorbate_builder",
            "provider": "pymatgen AdsorbateSiteFinder",
            "entrypoint": "find_adsorption_sites / build_adsorbate_candidates",
            "builder_operation_id": "build_adsorbate_candidates",
            "parameter_fields": [
                "slab_artifact_ref", "adsorbate", "height_angstrom",
                "distance_angstrom", "positions", "symm_reduce", "near_reduce",
            ],
            "required_parameters": [
                "slab_artifact_ref", "adsorbate", "height_angstrom",
                "distance_angstrom", "positions", "symm_reduce", "near_reduce",
            ],
            "structure_import": dict(structure_import),
            "dependencies": ["pymatgen", "ase"],
        },
        "interface": {
            "status": "UNSUPPORTED",
            "plugin_id": "interface_builder",
            "provider": None,
            "entrypoint": None,
            "parameter_fields": [],
            "required_parameters": [],
            "structure_import": dict(structure_import),
            "reason": "No interface lattice-matching/strain policy is implemented; an explicit approved mismatch strategy is required.",
            "dependencies": [],
        },
        "implicit solvation": {
            "status": "UNSUPPORTED",
            "plugin_id": "implicit_solvation_context",
            "provider": None,
            "entrypoint": None,
            "parameter_fields": [],
            "required_parameters": [],
            "structure_import": dict(structure_import),
            "reason": "Implicit-solvation models are engine- and method-specific; this structure layer does not invent a dielectric or cavity model.",
            "dependencies": [],
        },
        "explicit solvation": {
            "status": "SUPPORTED" if ase_available and shutil.which("packmol") else "UNSUPPORTED",
            "plugin_id": "packmol_explicit_solvent",
            "provider": "Packmol + ASE",
            "entrypoint": "build_explicit_solvent_box",
            "builder_operation_id": "build_explicit_solvent_box",
            "parameter_fields": ["solute_artifact_ref", "solvents", "box", "distance_tolerance_angstrom", "random_seed"],
            "required_parameters": ["solute_artifact_ref", "solvents", "box", "distance_tolerance_angstrom", "random_seed"],
            "structure_import": dict(structure_import),
            "dependencies": ["packmol==21.2.3", "ase"],
        },
        "transition-state initial path": {
            "status": "SUPPORTED" if ase_available else "UNSUPPORTED",
            "plugin_id": "ase_neb_idpp",
            "provider": "ASE NEB + IDPP",
            "entrypoint": "build_neb_initial_path",
            "builder_operation_id": "build_neb_initial_path",
            "parameter_fields": [
                "initial_artifact_ref", "final_artifact_ref", "atom_mapping_initial_to_final",
                "number_of_images", "endpoint_context", "idpp", "validation",
            ],
            "required_parameters": [
                "initial_artifact_ref", "final_artifact_ref", "atom_mapping_initial_to_final",
                "number_of_images", "endpoint_context", "idpp", "validation",
            ],
            "structure_import": dict(structure_import),
            "dependencies": ["ase"],
        },
        "coordination complex / fragment workflow": {
            "status": "PLANNABLE_ONLY",
            "plugin_id": "model_recipe_fragment_workflow",
            "provider": "existing ModelRecipe operation DAG contracts",
            "entrypoint": None,
            "parameter_fields": [],
            "required_parameters": [],
            "structure_import": dict(structure_import),
            "dependencies": [],
            "reason": "The existing Registry dispatches the #84/#86 providers and the #88 typed DAG executor; operations remain PLANNABLE_ONLY pending source Artifact custody, independent Validators, and scope/dependency verification.",
            "operations": _fragment_first_operation_descriptors(),
        },
    }


def structure_operation_descriptors(model_type: str | None = None) -> list[dict[str, Any]]:
    """Query route capabilities and versioned operation policies through one registry API."""
    routes = plugin_routes()
    selected: list[dict[str, Any]] = []
    target_family: str | None = None
    if model_type is None:
        route_values = routes.values()
    else:
        key = str(model_type).strip()
        upper = key.upper().replace(" ", "_")
        aliases = {
            "COORDINATION_COMPLEX": "coordination complex / fragment workflow",
            "COORDINATION": "coordination complex / fragment workflow",
            "FINITE_CLUSTER": "finite metal cluster",
            "FINITE_METAL_CLUSTER": "finite metal cluster",
            "CLUSTER": "finite metal cluster",
            "MOLECULE": "molecule/conformer",
            "MOLECULAR": "molecule/conformer",
        }
        route_key = aliases.get(upper, key)
        if route_key not in routes:
            normalized_keys = {
                str(candidate).upper().replace("-", "_").replace(" ", "_"): candidate
                for candidate in routes
            }
            route_key = normalized_keys.get(upper, route_key)
        route = routes.get(route_key)
        route_values = [route] if isinstance(route, Mapping) else []
        if route_key == "finite metal cluster":
            target_family = "FINITE_CLUSTER"
        elif route_key == "coordination complex / fragment workflow":
            target_family = "COORDINATION_COMPLEX"
        elif route_key == "molecule/conformer":
            target_family = "MOLECULE"
        elif isinstance(route, Mapping):
            target_family = upper
        else:
            target_family = None
    for route in route_values:
        if not isinstance(route, Mapping):
            continue
        operations = route.get("operations")
        if isinstance(operations, list):
            selected.extend(dict(item) for item in operations if isinstance(item, Mapping))

    # Versioned operation policies are exposed through this same public registry
    # query. Historical descriptor versions remain loadable for pinned Recipes,
    # while the current descriptor contributes the typed capability contract.
    from .operation_policy import list_operation_descriptors
    versioned = [
        item for item in list_operation_descriptors()
        if item.get("capability_id")
        and (target_family is None if model_type is None else target_family in (item.get("model_families") or []))
    ]
    for descriptor in versioned:
        identity = (
            descriptor.get("capability_id"),
            descriptor.get("capability_version"),
            descriptor.get("operation_id"),
            descriptor.get("provider_id"),
        )
        matches = [
            index for index, item in enumerate(selected)
            if (
                item.get("capability_id"), item.get("capability_version"),
                item.get("operation_id"), item.get("provider_id"),
            ) == identity
        ]
        if not matches:
            selected.append(dict(descriptor))
            continue
        for index in matches:
            existing = selected[index]
            for field in ("operation_id", "provider_id", "input_contract", "output_contract"):
                if existing.get(field) != descriptor.get(field):
                    raise ValueError(
                        "registered route capability conflicts with its pinned operation descriptor: "
                        f"{identity!r} ({field})"
                    )
            merged = dict(existing)
            merged.update(dict(descriptor))
            # The versioned operation policy owns the pinned callable/output
            # contract. Keep route-specific applicability metadata unless the
            # policy explicitly supplies a newer declaration for that field.
            for field in (
                "supported_elements", "supported_compositions", "composition_applicability_status",
                "geometry_types", "geometry_applicability_status",
                "platform_applicability_status", "platforms", "applicability_status",
                "source_evidence_status", "license_status", "invariants", "limits",
                "required_limit_fields", "known_failure_modes", "validation_receipt_contract",
                "scoped_execution_contract",
            ):
                if field not in descriptor and field in existing:
                    merged[field] = existing[field]
            selected[index] = merged
    return selected
def get_model_plugin_route(model_type: str) -> dict[str, Any]:
    routes = plugin_routes()
    token = str(model_type or "").strip()
    normalized = token.upper().replace("-", "_").replace(" ", "_")
    aliases = {
        "MOLECULE": "molecule/conformer", "MOLECULAR": "molecule/conformer",
        "CONFORMER": "molecule/conformer",
        "CRYSTAL": "crystal/supercell", "BULK_CRYSTAL": "crystal/supercell",
        "SURFACE": "slab/surface", "SLAB": "slab/surface", "ADSORPTION": "adsorption",
        "FINITE_CLUSTER": "finite metal cluster", "FINITE_METAL_CLUSTER": "finite metal cluster",
        "CLUSTER": "finite metal cluster", "INTERFACE": "interface",
        "IMPLICIT_SOLVATION_CONTEXT": "implicit solvation",
        "EXPLICIT_SOLVENT": "explicit solvation",
        "TRANSITION_STATE_PATH": "transition-state initial path",
        "COORDINATION_COMPLEX": "coordination complex / fragment workflow",
        "COORDINATION": "coordination complex / fragment workflow",
    }
    route_key = aliases.get(normalized, token)
    if route_key not in routes:
        normalized_keys = {
            str(candidate).upper().replace("-", "_").replace(" ", "_"): candidate
            for candidate in routes
        }
        route_key = normalized_keys.get(normalized, route_key)
    if route_key not in routes:
        return {
            "model_type": token,
            "status": "UNSUPPORTED",
            "reason": f"No registered structure capability for model type {token!r}",
        }
    route = routes[route_key]
    if not isinstance(route, Mapping):
        return {
            "model_type": token,
            "status": "IMPLEMENTATION_GAP",
            "reason": f"Registered structure capability for model type {token!r} is malformed.",
        }
    return {"model_type": normalized, **route}


def load_structure_model(
    source: Mapping[str, Any],
    *,
    structure_type: str = "atomistic",
) -> dict[str, Any]:
    """Load a SHA-pinned structure through ASE into the common ModelRecipe Mapping."""
    atoms, source_record = read_ase_source(source, "structure_source")
    mapping = ase_structure_mapping(
        atoms,
        structure_type=structure_type,
        source=source_record,
        metadata={"coordinate_units": "angstrom", "input_reader": "ASE"},
    )
    return mapping


def ase_to_pymatgen(atoms: Any):
    """Convert periodic ASE Atoms into pymatgen Structure without changing coordinates."""
    try:
        from pymatgen.core import Lattice, Structure
    except ImportError as exc:
        raise RuntimeError("pymatgen is optional; install the structure plugin requirements") from exc
    if not all(bool(flag) for flag in atoms.pbc):
        raise ValueError("pymatgen Structure conversion requires three-dimensional periodicity")
    if abs(float(atoms.cell.volume)) <= 1e-12:
        raise ValueError("periodic ASE structure has a zero-volume cell")
    return Structure(
        Lattice(atoms.cell.array),
        atoms.get_chemical_symbols(),
        atoms.get_positions(),
        coords_are_cartesian=True,
    )


def pymatgen_to_ase(structure: Any):
    """Convert pymatgen Structure/Molecule coordinates to ASE Atoms."""
    try:
        from ase import Atoms
        from pymatgen.core import Structure
    except ImportError as exc:
        raise RuntimeError("ASE and pymatgen are required for this conversion") from exc
    if isinstance(structure, Structure):
        return Atoms(
            symbols=[site.specie.symbol for site in structure],
            positions=structure.cart_coords,
            cell=structure.lattice.matrix,
            pbc=True,
        )
    # Molecule-like pymatgen objects have species and Cartesian coordinates but no cell.
    return Atoms(
        symbols=[site.specie.symbol if hasattr(site, "specie") else str(site.species_string)
                 for site in structure],
        positions=structure.cart_coords,
        pbc=False,
    )


def _read_pymatgen_structure(source: Mapping[str, Any], field_name: str = "structure"):
    from .core import validate_source_spec
    path, digest, issues = validate_source_spec(source, field_name)
    if issues:
        raise ValueError("; ".join(issues))
    try:
        from pymatgen.core import Structure
    except ImportError as exc:
        raise RuntimeError("pymatgen is optional; install pipeline_contracts/model_plugins/structure/requirements.txt") from exc
    structure = Structure.from_file(str(path))
    if len(structure) == 0:
        raise ValueError(f"{field_name} contains zero sites")
    return structure, {
        "path": str(path),
        "sha256": digest,
        "size_bytes": path.stat().st_size,
    }


def build_supercell(
    source: Mapping[str, Any],
    supercell_matrix: list[list[int]],
) -> dict[str, Any]:
    """Use pymatgen's mature Structure.make_supercell operation."""
    try:
        structure, source_record = _read_pymatgen_structure(source, "crystal_source")
        import numpy as np
        if (
            not isinstance(supercell_matrix, (list, tuple))
            or len(supercell_matrix) != 3
            or any(not isinstance(row, (list, tuple)) or len(row) != 3 for row in supercell_matrix)
            or any(isinstance(value, bool) or not isinstance(value, int) for row in supercell_matrix for value in row)
        ):
            return decision_result("supercell_matrix must contain nine explicit integers", plugin="pymatgen_supercell")
        matrix = np.asarray(supercell_matrix, dtype=int)
        if matrix.shape != (3, 3) or abs(round(float(np.linalg.det(matrix)))) < 1:
            return decision_result("supercell_matrix must be an explicit nonsingular 3x3 integer matrix", plugin="pymatgen_supercell")
        structure.make_supercell(matrix)
        atoms = pymatgen_to_ase(structure)
        mapping = ase_structure_mapping(
            atoms,
            structure_type="crystal/supercell",
            source=source_record,
            metadata={
                "builder": "pymatgen.Structure.make_supercell",
                "supercell_matrix": matrix.tolist(),
                "parent_site_count": len(structure) // abs(round(float(np.linalg.det(matrix)))),
            },
        )
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": "pymatgen_supercell",
            "status": "STRUCTURE_BUILT_FOR_REVIEW",
            "structure": mapping,
            "provenance": {
                "source_sha256": source_record["sha256"],
                "pymatgen_version": dependency_version("pymatgen", "pymatgen"),
                "ase_version": dependency_version("ase", "ase"),
            },
        }
    except Exception as exc:
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": "pymatgen_supercell",
            "status": "FAILED",
            "errors": [f"{type(exc).__name__}: {exc}"],
        }


def generate_slabs(
    source: Mapping[str, Any],
    recipe: Mapping[str, Any],
) -> dict[str, Any]:
    """Generate symmetry-distinct surfaces via pymatgen SlabGenerator."""
    required = (
        "miller_index", "min_slab_size_angstrom", "min_vacuum_size_angstrom",
        "center_slab", "primitive", "lll_reduce", "reorient_lattice",
        "symmetrically_distinct",
    )
    missing = [key for key in required if key not in recipe]
    if missing:
        return decision_result(
            "slab recipe lacks explicit settings: " + ", ".join(missing),
            plugin="pymatgen_slab_generator",
        )
    try:
        miller = recipe["miller_index"]
        if not isinstance(miller, (list, tuple)) or len(miller) != 3 or any(
            isinstance(x, bool) or not isinstance(x, int) for x in miller
        ):
            return decision_result("miller_index must be an explicit three-integer list", plugin="pymatgen_slab_generator")
        if not isinstance(recipe["center_slab"], bool) or not isinstance(recipe["primitive"], bool) or not isinstance(recipe["lll_reduce"], bool) or not isinstance(recipe["reorient_lattice"], bool) or not isinstance(recipe["symmetrically_distinct"], bool):
            return decision_result("slab boolean settings must be explicitly true/false", plugin="pymatgen_slab_generator")
        if float(recipe["min_slab_size_angstrom"]) <= 0 or float(recipe["min_vacuum_size_angstrom"]) < 0:
            return decision_result("slab and vacuum sizes must be positive/non-negative explicit values", plugin="pymatgen_slab_generator")
        structure, source_record = _read_pymatgen_structure(source, "bulk_structure")
        from pymatgen.core.surface import SlabGenerator
        generator = SlabGenerator(
            initial_structure=structure,
            miller_index=tuple(miller),
            min_slab_size=float(recipe["min_slab_size_angstrom"]),
            min_vacuum_size=float(recipe["min_vacuum_size_angstrom"]),
            lll_reduce=recipe["lll_reduce"],
            center_slab=recipe["center_slab"],
            primitive=recipe["primitive"],
            reorient_lattice=recipe["reorient_lattice"],
        )
        slabs = generator.get_slabs(symmetrically_distinct=recipe["symmetrically_distinct"])
        candidates = []
        for index, slab in enumerate(slabs):
            atoms = pymatgen_to_ase(slab)
            candidates.append(ase_structure_mapping(
                atoms,
                structure_type="slab/surface",
                source=source_record,
                metadata={
                    "builder": "pymatgen.SlabGenerator",
                    "candidate_index": index,
                    "miller_index": list(miller),
                    "min_slab_size_angstrom": float(recipe["min_slab_size_angstrom"]),
                    "min_vacuum_size_angstrom": float(recipe["min_vacuum_size_angstrom"]),
                    "center_slab": recipe["center_slab"],
                    "primitive": recipe["primitive"],
                    "lll_reduce": recipe["lll_reduce"],
                    "reorient_lattice": recipe["reorient_lattice"],
                    "symmetrically_distinct": recipe["symmetrically_distinct"],
                },
            ))
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": "pymatgen_slab_generator",
            "status": "CANDIDATES_READY_FOR_REVIEW" if candidates else "NO_CANDIDATES",
            "source": source_record,
            "candidates": candidates,
            "provenance": {
                "pymatgen_version": dependency_version("pymatgen", "pymatgen"),
                "ase_version": dependency_version("ase", "ase"),
            },
        }
    except Exception as exc:
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": "pymatgen_slab_generator",
            "status": "FAILED",
            "errors": [f"{type(exc).__name__}: {exc}"],
        }


def find_adsorption_sites(
    slab_source: Mapping[str, Any],
    recipe: Mapping[str, Any],
) -> dict[str, Any]:
    """Enumerate top/bridge/hollow candidates through pymatgen AdsorbateSiteFinder."""
    required = ("height_angstrom", "distance_angstrom", "positions", "symm_reduce", "near_reduce")
    missing = [key for key in required if key not in recipe]
    if missing:
        return decision_result(
            "adsorption recipe lacks explicit settings: " + ", ".join(missing),
            plugin="pymatgen_adsorption_sites",
        )
    if not isinstance(recipe["positions"], list) or not recipe["positions"]:
        return decision_result("positions must explicitly select adsorption site classes", plugin="pymatgen_adsorption_sites")
    if isinstance(recipe["symm_reduce"], bool) or isinstance(recipe["near_reduce"], bool):
        return decision_result("symm_reduce and near_reduce must be explicit numeric thresholds", plugin="pymatgen_adsorption_sites")
    try:
        slab, source_record = _read_pymatgen_structure(slab_source, "slab_source")
        from pymatgen.core.adsorption import AdsorbateSiteFinder
        finder = AdsorbateSiteFinder(slab, height=float(recipe["height_angstrom"]))
        sites = finder.find_adsorption_sites(
            distance=float(recipe["distance_angstrom"]),
            positions=list(recipe["positions"]),
            symm_reduce=float(recipe["symm_reduce"]),
            near_reduce=float(recipe["near_reduce"]),
        )
        candidates = []
        for site_type, coordinates in sites.items():
            for index, coordinate in enumerate(coordinates):
                record = {
                    "site_type": site_type,
                    "site_index": index,
                    "coordinate_angstrom": [float(x) for x in coordinate],
                    "source_sha256": source_record["sha256"],
                    "builder": "pymatgen.AdsorbateSiteFinder.find_adsorption_sites",
                    "settings": jsonable(recipe),
                }
                record["candidate_id"] = hashlib.sha256(
                    json.dumps(record, sort_keys=True).encode("utf-8")
                ).hexdigest()[:16]
                candidates.append(record)
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": "pymatgen_adsorption_sites",
            "status": "CANDIDATES_READY_FOR_REVIEW" if candidates else "NO_CANDIDATES",
            "source": source_record,
            "candidates": candidates,
            "provenance": {
                "pymatgen_version": dependency_version("pymatgen", "pymatgen"),
            },
        }
    except Exception as exc:
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": "pymatgen_adsorption_sites",
            "status": "FAILED",
            "errors": [f"{type(exc).__name__}: {exc}"],
        }



def build_adsorbate_candidates(
    slab_source: Mapping[str, Any],
    adsorbate_mapping: Mapping[str, Any],
    recipe: Mapping[str, Any],
) -> dict[str, Any]:
    """Place an explicit adsorbate at pymatgen-enumerated sites.

    No adsorption height, orientation, repeat, or site selection is guessed.
    The input adsorbate must already have explicit species and Cartesian
    coordinates in Angstrom.
    """
    required = (
        "height_angstrom", "distance_angstrom", "positions", "symm_reduce",
        "near_reduce", "translate", "reorient", "repeat",
    )
    missing = [key for key in required if key not in recipe]
    if missing:
        return decision_result(
            "adsorbate recipe lacks explicit settings: " + ", ".join(missing),
            plugin="pymatgen_adsorbate_builder",
        )
    if not isinstance(adsorbate_mapping, Mapping):
        return decision_result("adsorbate_mapping must be an explicit structure Mapping", plugin="pymatgen_adsorbate_builder")
    species = adsorbate_mapping.get("species")
    coordinates = adsorbate_mapping.get("positions_angstrom")
    if not isinstance(species, list) or not species or not isinstance(coordinates, list) or len(coordinates) != len(species):
        return decision_result("adsorbate_mapping requires matching non-empty species and positions_angstrom arrays", plugin="pymatgen_adsorbate_builder")
    if type(recipe["translate"]) is not bool or type(recipe["reorient"]) is not bool:
        return decision_result("translate and reorient must be explicit booleans", plugin="pymatgen_adsorbate_builder")
    repeat = recipe["repeat"]
    if repeat is not None and (
        not isinstance(repeat, (list, tuple)) or len(repeat) != 3
        or any(isinstance(value, bool) or not isinstance(value, int) or value < 1 for value in repeat)
    ):
        return decision_result("repeat must be null or an explicit three-positive-integer list", plugin="pymatgen_adsorbate_builder")
    try:
        slab, source_record = _read_pymatgen_structure(slab_source, "slab_source")
        from pymatgen.core import Molecule
        from pymatgen.core.adsorption import AdsorbateSiteFinder
        molecule = Molecule(species, coordinates)
        finder = AdsorbateSiteFinder(slab, height=float(recipe["height_angstrom"]))
        sites = finder.find_adsorption_sites(
            distance=float(recipe["distance_angstrom"]),
            positions=list(recipe["positions"]),
            symm_reduce=float(recipe["symm_reduce"]),
            near_reduce=float(recipe["near_reduce"]),
        )
        candidates = []
        for site_type, coordinates_list in sites.items():
            for site_index, coordinate in enumerate(coordinates_list):
                adsorbed = finder.add_adsorbate(
                    molecule,
                    coordinate,
                    repeat=repeat,
                    translate=recipe["translate"],
                    reorient=recipe["reorient"],
                )
                atoms = pymatgen_to_ase(adsorbed)
                metadata = {
                    "builder": "pymatgen.AdsorbateSiteFinder.add_adsorbate",
                    "site_type": site_type,
                    "site_index": site_index,
                    "adsorption_coordinate_angstrom": [float(x) for x in coordinate],
                    "adsorbate_structure": jsonable(adsorbate_mapping),
                    "settings": jsonable(recipe),
                    "source_sha256": source_record["sha256"],
                }
                structure_mapping = ase_structure_mapping(
                    atoms,
                    structure_type="adsorption",
                    source=source_record,
                    metadata=metadata,
                )
                candidate_id = hashlib.sha256(
                    json.dumps(structure_mapping, sort_keys=True).encode("utf-8")
                ).hexdigest()[:16]
                candidates.append({"candidate_id": candidate_id, "structure": structure_mapping})
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": "pymatgen_adsorbate_builder",
            "status": "CANDIDATES_READY_FOR_REVIEW" if candidates else "NO_CANDIDATES",
            "source": source_record,
            "candidates": candidates,
            "provenance": {
                "pymatgen_version": dependency_version("pymatgen", "pymatgen"),
                "ase_version": dependency_version("ase", "ase"),
            },
        }
    except Exception as exc:
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": "pymatgen_adsorbate_builder",
            "status": "FAILED",
            "errors": [f"{type(exc).__name__}: {exc}"],
        }


def build_finite_metal_cluster(
    recipe: Mapping[str, Any],
    *,
    output_path: str | Path,
) -> dict[str, Any]:
    """Generate a parameterized finite cluster with ASE and exact byte read-back.

    Geometry, size, composition and alloy site ordering are request data. This
    function does not infer an alloy arrangement, optimize coordinates or
    grant scientific approval.
    """
    plugin = "ase_finite_metal_cluster"
    if not isinstance(recipe, Mapping):
        return decision_result("finite-cluster parameters must be a Mapping", plugin=plugin)

    import hashlib
    import json
    import numpy as np

    envelope = dict(recipe)
    raw_parameters = envelope.get("construction_parameters")
    values = dict(raw_parameters) if isinstance(raw_parameters, Mapping) else dict(envelope)
    for metadata_key in (
        "owner_construction_decision", "project_id", "project_run_id", "target_id",
        "selected_candidate_binding",
    ):
        if metadata_key in envelope:
            values[metadata_key] = envelope[metadata_key]
    if values.get("composition") is None and isinstance(envelope.get("composition"), Mapping):
        values["composition"] = dict(envelope["composition"])
    if values.get("shape") is None:
        geometry = values.get("geometry_type", values.get("geometry"))
        if geometry is not None:
            values["shape"] = geometry
    shape = str(values.get("shape") or "").strip().lower()
    if shape not in {"icosahedron", "decahedron", "octahedron", "cuboctahedron", "wulff"}:
        return decision_result("shape must name a registered ASE finite-cluster constructor", plugin=plugin)

    raw_composition = values.get("composition", values.get("expected_composition"))
    if raw_composition is None and isinstance(values.get("element"), str):
        raw_composition = {str(values["element"]): values.get("target_atom_count")}
    if not isinstance(raw_composition, Mapping) or not raw_composition:
        return decision_result("composition must be an explicit element-symbol to positive-integer count mapping", plugin=plugin)
    composition: dict[str, int] = {}
    for symbol, count in raw_composition.items():
        if (
            not isinstance(symbol, str) or not symbol.strip()
            or isinstance(count, bool) or not isinstance(count, int) or count < 1
        ):
            return decision_result("composition requires element symbols and positive integer counts", plugin=plugin)
        composition[symbol.strip()] = int(count)
    if len(composition) != len(raw_composition):
        return decision_result("composition contains duplicate normalized element symbols", plugin=plugin)

    seed_element = values.get("element")
    if seed_element is None:
        seed_element = sorted(composition)[0]
    if not isinstance(seed_element, str) or seed_element not in composition:
        return decision_result("element, when supplied, must be one of the explicitly requested composition elements", plugin=plugin)

    lattice = values.get("lattice_constant_angstrom")
    nearest_neighbor = values.get("nearest_neighbor_distance_angstrom")
    lattice_structure = values.get("lattice_structure")
    scale_value = values.get("scale_value_angstrom")
    scale_meaning = values.get("scale_meaning")
    if lattice is None and nearest_neighbor is None and scale_value is not None and scale_meaning is not None:
        try:
            lattice = resolve_ase_lattice_constant_angstrom(
                scale_value,
                scale_meaning=str(scale_meaning).strip().upper(),
                lattice_structure=lattice_structure,
            )
        except ValueError as exc:
            return decision_result(str(exc), plugin=plugin)
    if lattice is not None and nearest_neighbor is not None:
        return decision_result("provide either lattice_constant_angstrom or nearest_neighbor_distance_angstrom, not both", plugin=plugin)
    if lattice is None and nearest_neighbor is not None:
        if isinstance(nearest_neighbor, bool) or not isinstance(nearest_neighbor, (int, float)) or not math.isfinite(float(nearest_neighbor)) or float(nearest_neighbor) <= 0:
            return decision_result("nearest_neighbor_distance_angstrom must be a positive finite number", plugin=plugin)
        conversions = {
            "fcc": math.sqrt(2.0),
            "bcc": 2.0 / math.sqrt(3.0),
            "sc": 1.0,
        }
        if lattice_structure not in conversions:
            return decision_result("nearest-neighbor conversion requires explicit lattice_structure=fcc, bcc or sc", plugin=plugin)
        lattice = float(nearest_neighbor) * conversions[str(lattice_structure)]
    if isinstance(lattice, bool) or not isinstance(lattice, (int, float)) or not math.isfinite(float(lattice)) or float(lattice) <= 0:
        return decision_result("lattice_constant_angstrom or a convertible characteristic bond length is required", plugin=plugin)
    expected_nearest_neighbor_distance = None
    scale_lattice_structure = None
    nearest_neighbor_tolerance = values.get(
        "nearest_neighbor_distance_tolerance_angstrom",
        DEFAULT_NEAREST_NEIGHBOR_DISTANCE_TOLERANCE_ANGSTROM,
    )
    if isinstance(nearest_neighbor_tolerance, bool) or not isinstance(nearest_neighbor_tolerance, (int, float)) or not math.isfinite(float(nearest_neighbor_tolerance)) or float(nearest_neighbor_tolerance) < 0:
        return decision_result("nearest_neighbor_distance_tolerance_angstrom must be a finite non-negative number", plugin=plugin)
    nearest_neighbor_tolerance = float(nearest_neighbor_tolerance)
    if nearest_neighbor is not None:
        expected_nearest_neighbor_distance = float(nearest_neighbor)
        scale_lattice_structure = str(lattice_structure or "").strip().lower()
    elif lattice_structure is not None and lattice is not None:
        scale_lattice_structure = str(lattice_structure).strip().lower()
        if scale_lattice_structure in {"fcc", "bcc", "sc"}:
            expected_nearest_neighbor_distance = resolve_ase_nearest_neighbor_distance_angstrom(
                float(lattice), lattice_structure=scale_lattice_structure
            )
    if scale_meaning is not None:
        raw_scale = scale_value if scale_value is not None else lattice
        if raw_scale is None:
            return decision_result("scale_meaning requires scale_value_angstrom or lattice_constant_angstrom", plugin=plugin)
        normalized_meaning = str(scale_meaning).strip().upper()
        scale_lattice_structure = str(lattice_structure or "").strip().lower()
        if not scale_lattice_structure and normalized_meaning.endswith("_LATTICE_CONSTANT"):
            scale_lattice_structure = normalized_meaning.split("_", 1)[0].lower()
        try:
            resolved_lattice = resolve_ase_lattice_constant_angstrom(
                raw_scale, scale_meaning=normalized_meaning, lattice_structure=lattice_structure
            )
            expected_nearest_neighbor_distance = resolve_ase_nearest_neighbor_distance_angstrom(
                resolved_lattice, lattice_structure=scale_lattice_structure
            )
        except ValueError as exc:
            return decision_result(str(exc), plugin=plugin)
        if scale_value is not None and lattice is not None and not math.isclose(
            float(lattice), resolved_lattice, rel_tol=0.0, abs_tol=1e-9
        ):
            return decision_result("lattice_constant_angstrom conflicts with the resolved scale semantics", plugin=plugin)
        lattice = resolved_lattice
    elif scale_value is not None:
        return decision_result("scale_value_angstrom requires an explicit scale_meaning", plugin=plugin)
    elif "nearest_neighbor_distance_tolerance_angstrom" in values and expected_nearest_neighbor_distance is None:
        return decision_result("nearest_neighbor_distance_tolerance_angstrom requires an explicit, resolvable lattice or nearest-neighbor scale", plugin=plugin)
    minimum_distance = values.get(
        "min_interatomic_distance_angstrom", DEFAULT_MIN_INTERATOMIC_DISTANCE_ANGSTROM
    )
    if isinstance(minimum_distance, bool):
        return decision_result("min_interatomic_distance_angstrom must be positive and finite", plugin=plugin)
    try:
        minimum_distance = float(minimum_distance)
    except (TypeError, ValueError):
        return decision_result("min_interatomic_distance_angstrom must be positive and finite", plugin=plugin)
    if not math.isfinite(minimum_distance) or minimum_distance <= 0:
        return decision_result("min_interatomic_distance_angstrom must be positive and finite", plugin=plugin)
    legacy_vacuum = values.get("vacuum_angstrom")
    canonical_vacuum = values.get("vacuum_padding_per_side_angstrom")
    if legacy_vacuum is not None and canonical_vacuum is not None and legacy_vacuum != canonical_vacuum:
        return decision_result("vacuum_angstrom conflicts with vacuum_padding_per_side_angstrom", plugin=plugin)
    vacuum = canonical_vacuum if canonical_vacuum is not None else legacy_vacuum
    if vacuum is None:
        return decision_result("vacuum_padding_per_side_angstrom must be explicit", plugin=plugin)
    if isinstance(vacuum, bool) or not isinstance(vacuum, (int, float)) or not math.isfinite(float(vacuum)) or float(vacuum) < 0:
        return decision_result("vacuum_padding_per_side_angstrom must be a finite non-negative number", plugin=plugin)

    shell_values = [
        values[key] for key in ("number_of_shells", "noshells", "layers")
        if values.get(key) is not None
    ]
    if shell_values and any(item != shell_values[0] for item in shell_values):
        return decision_result("number_of_shells, noshells and layers aliases conflict", plugin=plugin)
    if shell_values:
        if isinstance(shell_values[0], bool) or not isinstance(shell_values[0], int) or shell_values[0] < 1:
            return decision_result("shell/layer count must be a positive integer", plugin=plugin)
        values["number_of_shells"] = int(shell_values[0])

    required_by_shape = {
        "icosahedron": {"number_of_shells"},
        "decahedron": {"p", "q", "r"},
        "octahedron": {"length", "cutoff"},
        "wulff": {"surfaces", "surface_energies_ev_angstrom2", "target_atom_count", "lattice_structure", "rounding"},
    }
    for name in required_by_shape[shape]:
        value = values.get(name)
        if value is None or value == "":
            return decision_result(f"{shape} requires explicit parameter {name}", plugin=plugin)

    if shape == "decahedron":
        for name, minimum in (("p", 1), ("q", 1), ("r", 0)):
            value = values[name]
            if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
                return decision_result(f"decahedron {name} must be an integer >= {minimum}", plugin=plugin)
    if shape in {"octahedron", "cuboctahedron"}:
        for name, minimum in (("length", 1), ("cutoff", 0)):
            value = values[name]
            if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
                return decision_result(f"{shape} {name} must be an integer >= {minimum}", plugin=plugin)
        if shape == "cuboctahedron" and values["cutoff"] != values["length"] - 2:
            return decision_result("cuboctahedron requires the explicit ASE Octahedron relation cutoff=length-2", plugin=plugin)
    if shape == "wulff":
        if values["lattice_structure"] not in {"fcc", "bcc", "sc"}:
            return decision_result("Wulff lattice_structure must be fcc, bcc or sc", plugin=plugin)
        if values["rounding"] not in {"closest", "above", "below"}:
            return decision_result("Wulff rounding must be closest, above or below", plugin=plugin)
        if isinstance(values["target_atom_count"], bool) or not isinstance(values["target_atom_count"], int) or values["target_atom_count"] < 1:
            return decision_result("Wulff target_atom_count must be a positive integer", plugin=plugin)
        surfaces = values["surfaces"]
        energies = values["surface_energies_ev_angstrom2"]
        if not isinstance(surfaces, list) or not surfaces or not isinstance(energies, list) or len(energies) != len(surfaces):
            return decision_result("Wulff surfaces and surface energies must be matching non-empty lists", plugin=plugin)
        if any(
            not isinstance(surface, (list, tuple)) or len(surface) != 3
            or any(isinstance(item, bool) or not isinstance(item, int) for item in surface)
            or all(item == 0 for item in surface)
            for surface in surfaces
        ):
            return decision_result("each Wulff surface must be a non-zero integer Miller triplet", plugin=plugin)
        if any(
            isinstance(item, bool) or not isinstance(item, (int, float))
            or not math.isfinite(float(item)) or float(item) <= 0
            for item in energies
        ):
            return decision_result("Wulff surface energies must be positive finite values", plugin=plugin)

    allowed = {
        "shape", "composition", "expected_composition", "element",
        "lattice_constant_angstrom", "nearest_neighbor_distance_angstrom",
        "lattice_structure", "vacuum_angstrom", "vacuum_padding_per_side_angstrom",
        "number_of_shells", "noshells", "layers", "p", "q", "r", "length", "cutoff",
        "surfaces", "surface_energies_ev_angstrom2", "target_atom_count", "rounding",
        "alloy_site_ordering", "alloy_ordering_method", "random_seed",
        "scale_value_angstrom", "scale_meaning", "min_interatomic_distance_angstrom",
        "nearest_neighbor_distance_tolerance_angstrom",
        # Exact source-backed cartesian-seed metadata (generic audit envelope).
        "schema_version", "geometry", "coordinate_unit", "seed_status",
        "center_shell_distance_angstrom", "shell_nearest_neighbor_distance_angstrom",
        "distance_tolerance_angstrom", "distance_evidence_refs",
        "project_id", "project_run_id", "target_id", "owner_construction_decision",
        "selected_candidate_binding",
        # Provenance envelope keys supplied by the frozen ModelRecipe dispatch.
        "model_recipe", "model_recipe_sha256", "construction_parameters",
        "construction_parameters_sha256", "construction_parameter_sources",
        "construction_parameter_sources_sha256", "operation_descriptor_ref",
        "construction_step_id",
    }
    unknown = sorted(set(values) - allowed)
    if unknown:
        return decision_result(f"unsupported {shape} parameter(s): {unknown}", plugin=plugin)

    owner_decision = values.get("owner_construction_decision")
    if not isinstance(owner_decision, Mapping):
        return decision_result("exact Owner construction DecisionRecord provenance is required", plugin=plugin)
    approval_ref = owner_decision.get("approval_ref")
    owner_sha = str(owner_decision.get("decision_sha256") or "").lower()
    selected_binding = values.get("selected_candidate_binding")
    standard_construction_approval = (
        owner_decision.get("subject") == "model_recipe.construction_mode"
        and owner_decision.get("selected_value") == "OWNER_APPROVED_BUILDER_GENERATION"
    )
    selected_candidate_approval = (
        owner_decision.get("subject") == "finite_cluster_candidate_selection"
        and isinstance(selected_binding, Mapping)
        and owner_decision.get("selected_value") == selected_binding.get("selected_candidate_id")
        and owner_decision.get("applicable_scope") == (
            f"CandidateSet {selected_binding.get('candidate_set_id')}"
        )
        and all(
            isinstance(selected_binding.get(key), str)
            and len(selected_binding.get(key)) == 64
            and all(char in "0123456789abcdef" for char in selected_binding.get(key).lower())
            for key in ("candidate_set_sha256", "selected_candidate_sha256")
        )
        and isinstance(selected_binding.get("candidate_set_id"), str)
        and bool(selected_binding.get("candidate_set_id").strip())
        and isinstance(selected_binding.get("selected_candidate_id"), str)
        and bool(selected_binding.get("selected_candidate_id").strip())
    )
    if not (
        (standard_construction_approval or selected_candidate_approval)
        and owner_decision.get("project_id") == values.get("project_id")
        and owner_decision.get("project_run_id") == values.get("project_run_id")
        and owner_decision.get("target_id") == values.get("target_id")
        and not str(owner_decision.get("owner_identity") or "").strip() == ""
        and owner_decision.get("owner_authority") in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}
        and owner_decision.get("requires_user_approval") is False
        and isinstance(approval_ref, Mapping)
        and approval_ref.get("object_type") == "LifecycleOwnerDecisionRecord"
        and isinstance(approval_ref.get("object_id"), str)
        and bool(approval_ref.get("object_id").strip())
        and (
            owner_decision.get("decision_record_id") is None
            or str(owner_decision.get("decision_record_id")).strip() == approval_ref.get("object_id")
        )
        and isinstance(approval_ref.get("sha256"), str)
        and approval_ref.get("sha256").lower() == owner_sha
        and len(owner_sha) == 64
        and all(char in "0123456789abcdef" for char in owner_sha)
    ):
        return decision_result("Owner construction receipt is invalid or does not match its audited SHA-256", plugin=plugin)
    model_recipe = envelope.get("model_recipe")
    validated_parameter_sources: list[dict[str, Any]] | None = None
    model_recipe_sha256 = envelope.get("model_recipe_sha256")
    if isinstance(model_recipe, Mapping):
        raw_source_rows = envelope.get("construction_parameter_sources")
        if not isinstance(raw_parameters, Mapping):
            return decision_result("construction_parameters mapping is required with ModelRecipe provenance", plugin=plugin)
        try:
            from pipeline_contracts.scientific_planning.structure_builder_runtime import (
                _validate_construction_parameter_sources,
            )
            from pipeline_contracts.scientific_planning.bundle import canonical_sha256
            actual_recipe_sha = canonical_sha256(dict(model_recipe))
            if model_recipe_sha256 != actual_recipe_sha:
                raise ValueError("ModelRecipe SHA-256 does not match the exact frozen ModelRecipe")
            if model_recipe.get("project_id") != values.get("project_id") or model_recipe.get("project_run_id") != values.get("project_run_id") or model_recipe.get("target_id") != values.get("target_id"):
                raise ValueError("ModelRecipe Project/Run/target binding differs from the Owner construction request")
            model_owner_rows = [
                row for row in (model_recipe.get("decision_records") or [])
                if isinstance(row, Mapping) and row.get("subject") == "model_recipe.construction_mode"
            ]
            if len(model_owner_rows) != 1:
                raise ValueError("ModelRecipe must carry exactly one construction-mode DecisionRecord")
            model_owner = model_owner_rows[0]
            model_owner_ref = model_owner.get("approval_ref")
            if (
                model_owner.get("decision_id") != owner_decision.get("decision_id")
                or not isinstance(model_owner_ref, Mapping)
                or dict(model_owner_ref) != dict(approval_ref)
                or model_owner_ref.get("sha256") != owner_sha
            ):
                raise ValueError("Builder Owner receipt does not match the ModelRecipe DecisionRecord")
            validated_parameter_sources = _validate_construction_parameter_sources(
                model_recipe,
                dict(raw_parameters),
                raw_source_rows,
                envelope.get("operation_descriptor_ref"),
            )
            expected_parameters_sha = canonical_sha256(dict(raw_parameters))
            if envelope.get("construction_parameters_sha256") != expected_parameters_sha:
                raise ValueError("construction parameter SHA-256 does not match exact Builder parameters")
            raw_sources_sha = canonical_sha256(list(raw_source_rows) if isinstance(raw_source_rows, list) else raw_source_rows)
            if envelope.get("construction_parameter_sources_sha256") != raw_sources_sha:
                raise ValueError("construction parameter sources SHA-256 does not match exact source rows before validation")
        except Exception as exc:
            return decision_result(
                f"finite-cluster parameter provenance validation failed: {type(exc).__name__}: {exc}",
                plugin=plugin,
            )
    elif not selected_candidate_approval:
        return decision_result(
            "a frozen ModelRecipe and exact per-parameter source provenance are required for generic finite-cluster generation",
            plugin=plugin,
        )

    target = Path(output_path).expanduser().resolve()
    temporary = target.with_name(f".{target.name}.ase-building")
    if target.exists() or temporary.exists():
        return decision_result("Builder output path already exists; existing files are never overwritten", plugin=plugin)

    try:
        from ase.cluster import Decahedron, Icosahedron, Octahedron
        from ase.cluster.wulff import wulff_construction
        from ase.data import atomic_numbers
        from ase.io import read, write

        unknown_symbols = sorted(symbol for symbol in composition if symbol not in atomic_numbers or atomic_numbers[symbol] <= 0)
        if unknown_symbols:
            return decision_result(f"unknown ASE chemical symbol(s): {unknown_symbols}", plugin=plugin)

        if shape == "icosahedron":
            api = "ase.cluster.Icosahedron"
            atoms = Icosahedron(str(seed_element), int(values["number_of_shells"]), latticeconstant=float(lattice))
        elif shape == "decahedron":
            api = "ase.cluster.Decahedron"
            atoms = Decahedron(str(seed_element), int(values["p"]), int(values["q"]), int(values["r"]), latticeconstant=float(lattice))
        elif shape in {"octahedron", "cuboctahedron"}:
            api = "ase.cluster.Octahedron"
            atoms = Octahedron(str(seed_element), int(values["length"]), cutoff=int(values["cutoff"]), latticeconstant=float(lattice), alloy=False)
        else:
            api = "ase.cluster.wulff.wulff_construction"
            atoms = wulff_construction(
                str(seed_element),
                surfaces=[tuple(int(x) for x in surface) for surface in values["surfaces"]],
                energies=[float(x) for x in values["surface_energies_ev_angstrom2"]],
                size=int(values["target_atom_count"]),
                structure=str(values["lattice_structure"]),
                rounding=str(values["rounding"]),
                latticeconstant=float(lattice),
            )

        if len(atoms) < 1:
            return decision_result("ASE returned an empty cluster", plugin=plugin)
        requested_atom_count = sum(composition.values())
        if len(atoms) != requested_atom_count:
            return decision_result(
                f"ASE constructor produced {len(atoms)} atoms but explicit composition requires {requested_atom_count}",
                plugin=plugin,
            )

        # A unary composition is fully specified by its element. For alloys,
        # atom-site occupancy must be explicitly supplied or deterministically
        # generated by a separately approved seeded ordering decision.
        if len(composition) == 1:
            unary_symbol, unary_count = next(iter(composition.items()))
            assigned_symbols = [unary_symbol] * unary_count
        elif isinstance(values.get("alloy_site_ordering"), list):
            assigned_symbols = list(values["alloy_site_ordering"])
            if len(assigned_symbols) != len(atoms):
                return decision_result("alloy_site_ordering length must equal the generated atom count", plugin=plugin)
        elif values.get("alloy_ordering_method") == "RANDOM_SEEDED":
            seed = values.get("random_seed")
            if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
                return decision_result("RANDOM_SEEDED alloy ordering requires an explicit non-negative integer random_seed", plugin=plugin)
            assigned_symbols = [
                symbol for symbol, count in sorted(composition.items())
                for _ in range(count)
            ]
            assigned_symbols = np.random.default_rng(seed).permutation(assigned_symbols).tolist()
        else:
            return decision_result(
                "multi-element composition requires explicit alloy_site_ordering or Owner-approved RANDOM_SEEDED ordering",
                plugin=plugin,
            )
        assigned_counts: dict[str, int] = {}
        for symbol in assigned_symbols:
            if not isinstance(symbol, str) or symbol not in composition:
                return decision_result("alloy_site_ordering contains an element outside the explicit composition", plugin=plugin)
            assigned_counts[symbol] = assigned_counts.get(symbol, 0) + 1
        if assigned_counts != dict(composition):
            return decision_result("alloy site ordering counts do not match the exact requested composition", plugin=plugin)
        atoms.set_chemical_symbols(assigned_symbols)

        atoms.set_pbc(False)
        atoms.center(vacuum=float(vacuum))
        symbols = atoms.get_chemical_symbols()
        composition_readback = {symbol: symbols.count(symbol) for symbol in sorted(set(symbols))}
        if composition_readback != dict(sorted(composition.items())):
            return decision_result("ASE returned a composition inconsistent with the explicit occupancy request", plugin=plugin)
        positions = atoms.get_positions()
        if not all(math.isfinite(float(value)) for row in positions for value in row):
            return decision_result("ASE returned non-finite cluster coordinates", plugin=plugin)
        steric_report = minimum_interatomic_distance_report(
            positions, species=symbols,
            atom_ids=[f"atom-{index}" for index in range(len(atoms))],
            min_interatomic_distance_angstrom=minimum_distance,
        )
        if steric_report["status"] != "PASS":
            return decision_result(
                "ASE cluster failed the minimum interatomic distance gate: "
                + format_interatomic_distance_violations(steric_report),
                plugin=plugin,
            )
        nearest_neighbor_validation = None
        if expected_nearest_neighbor_distance is not None:
            nearest_neighbor_validation = nearest_neighbor_scale_validation_report(
                steric_report["observed_minimum_distance_angstrom"],
                expected_nearest_neighbor_distance,
                tolerance_angstrom=nearest_neighbor_tolerance,
            )
            if nearest_neighbor_validation["status"] != "PASS":
                return decision_result(
                    "ASE cluster first-shell nearest-neighbor distance does not match the declared "
                    "scale semantics: "
                    f"observed={nearest_neighbor_validation['observed_nearest_neighbor_distance_angstrom']!r} Å, "
                    f"expected={expected_nearest_neighbor_distance:.6f} Å, "
                    f"tolerance={nearest_neighbor_tolerance:.6f} Å",
                    plugin=plugin,
                )

        # The independent Validator reopens the exact output bytes. Embed the
        # SHA-bound provenance into those bytes so Owner lineage, ModelRecipe
        # SHA and every parameter source remain auditable without trusting the
        # in-memory return value of this Builder.
        metadata = {
            "builder_api": api,
            "shape": shape,
            "composition": composition_readback,
            "vacuum_padding_per_side_angstrom": float(vacuum),
            "vacuum_padding_semantics": "Equal Cartesian padding on both faces of every axis via ASE Atoms.center(vacuum=value).",
            "explicit_parameters": {
                key: value for key, value in values.items()
                if key not in {"project_id", "project_run_id", "target_id", "owner_construction_decision", "selected_candidate_binding"}
            },
            "owner_construction_decision": {
                "decision_id": owner_decision.get("decision_id"),
                "decision_record_id": approval_ref.get("object_id"),
                "subject": owner_decision.get("subject"),
                "selected_value": owner_decision.get("selected_value"),
                "applicable_scope": owner_decision.get("applicable_scope"),
                "project_id": owner_decision.get("project_id"),
                "project_run_id": owner_decision.get("project_run_id"),
                "target_id": owner_decision.get("target_id"),
                "owner_identity": owner_decision.get("owner_identity"),
                "owner_authority": owner_decision.get("owner_authority"),
                "requires_user_approval": owner_decision.get("requires_user_approval"),
                "decision_sha256": owner_sha,
                "approval_ref": dict(approval_ref),
            },
            "selected_candidate_binding": (
                dict(selected_binding) if isinstance(selected_binding, Mapping) else None
            ),
            "model_recipe_sha256": envelope.get("model_recipe_sha256"),
            "construction_parameters_sha256": envelope.get("construction_parameters_sha256"),
            "construction_parameter_sources_sha256": (
                canonical_sha256(validated_parameter_sources)
                if validated_parameter_sources is not None else None
            ),
            "construction_parameter_sources": validated_parameter_sources,
            "operation_descriptor_ref": envelope.get("operation_descriptor_ref"),
            "construction_step_id": envelope.get("construction_step_id"),
            "topology_status": "NOT_EVALUATED_BY_BUILDER",
            "relaxation_status": "NOT_PERFORMED",
            "scientific_approval": False,
            "atom_id_semantics": "The outer adapter assigns deterministic builder-local indices via a stable, unique atom_id array; these are not source atom IDs.",
            "readback_coordinate_tolerance_angstrom": 1e-8,
        }
        atoms.info["pipeline_finite_cluster_build"] = json.dumps(
            metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        # Every generated candidate must carry a stable, unique atom_id array:
        # downstream readback and KIND mapping consume that exact field.
        import numpy as np
        atoms.set_array(
            "atom_id",
            np.asarray([f"atom:{index + 1:06d}" for index in range(len(atoms))], dtype=str),
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        # Owner/OCR provenance can contain Unicode; force UTF-8 so the exact
        # bytes are stable on Windows where the default codec is cp1252.
        with temporary.open("w", encoding="utf-8", newline="") as stream:
            write(stream, atoms, format="extxyz")
        with temporary.open("r", encoding="utf-8") as stream:
            readback = read(stream, format="extxyz")
        if (
            len(readback) != len(atoms)
            or readback.get_chemical_symbols() != symbols
            or readback.pbc.tolist() != [False, False, False]
            or not all(math.isfinite(float(value)) for row in readback.get_positions() for value in row)
        ):
            temporary.unlink(missing_ok=True)
            return {
                "schema_version": PLUGIN_SCHEMA_VERSION, "plugin": plugin, "status": "FAILED",
                "errors": ["ASE extxyz read-back did not preserve atom count, composition, finite coordinates or non-periodic boundary conditions"],
                "artifacts": [], "provenance": {"ase_version": dependency_version("ase", "ase"), "builder_api": api},
            }
        coordinate_tolerance = 1e-8
        coordinate_delta = np.abs(readback.get_positions() - positions)
        max_coordinate_delta = float(np.max(coordinate_delta)) if coordinate_delta.size else 0.0
        if max_coordinate_delta > coordinate_tolerance:
            temporary.unlink(missing_ok=True)
            return {
                "schema_version": PLUGIN_SCHEMA_VERSION, "plugin": plugin, "status": "FAILED",
                "errors": ["ASE extxyz read-back changed Cartesian coordinates"],
                "artifacts": [], "provenance": {"ase_version": dependency_version("ase", "ase"), "builder_api": api},
            }
        readback_steric_report = minimum_interatomic_distance_report(
            readback.get_positions(), species=readback.get_chemical_symbols(),
            atom_ids=[f"atom-{index}" for index in range(len(readback))],
            min_interatomic_distance_angstrom=minimum_distance,
        )
        if readback_steric_report["status"] != "PASS":
            temporary.unlink(missing_ok=True)
            return {
                "schema_version": PLUGIN_SCHEMA_VERSION,
                "plugin": plugin,
                "status": "FAILED",
                "errors": [
                    "ASE extxyz read-back failed the minimum interatomic distance gate: "
                    + format_interatomic_distance_violations(readback_steric_report)
                ],
                "artifacts": [],
                "provenance": {"ase_version": dependency_version("ase", "ase"), "builder_api": api},
            }
        readback_nearest_neighbor_validation = None
        if expected_nearest_neighbor_distance is not None:
            readback_nearest_neighbor_validation = nearest_neighbor_scale_validation_report(
                readback_steric_report["observed_minimum_distance_angstrom"],
                expected_nearest_neighbor_distance,
                tolerance_angstrom=nearest_neighbor_tolerance,
            )
            if readback_nearest_neighbor_validation["status"] != "PASS":
                temporary.unlink(missing_ok=True)
                return {
                    "schema_version": PLUGIN_SCHEMA_VERSION,
                    "plugin": plugin,
                    "status": "FAILED",
                    "errors": [
                        "ASE extxyz read-back first-shell nearest-neighbor distance does not match "
                        "the declared scale semantics: "
                        f"observed={readback_nearest_neighbor_validation['observed_nearest_neighbor_distance_angstrom']!r} Å, "
                        f"expected={expected_nearest_neighbor_distance:.6f} Å, "
                        f"tolerance={nearest_neighbor_tolerance:.6f} Å"
                    ],
                    "artifacts": [],
                    "provenance": {"ase_version": dependency_version("ase", "ase"), "builder_api": api},
                }
        temporary.replace(target)
        from .core import sha256_file
        output_sha256 = sha256_file(target)
        output_size = target.stat().st_size
        record = {
            **artifact_record(target, target.parent),
            "path": str(target.resolve()),
            "format": "extxyz",
            "format_id": "extxyz",
            "sha256": output_sha256,
            "size_bytes": output_size,
            "nearest_neighbor_distance_validation": readback_nearest_neighbor_validation,
        }
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": plugin,
            "status": "STRUCTURE_BUILT_FOR_REVIEW",
            "structure": ase_structure_mapping(atoms, structure_type="finite_metal_cluster", metadata=metadata),
            "artifacts": [record],
            "output_record": record,
            "validation": {
                "status": "PASS", "readback": "PASS",
                "cartesian_coordinate_tolerance_angstrom": coordinate_tolerance,
                "max_cartesian_coordinate_delta_angstrom": max_coordinate_delta,
                "minimum_interatomic_distance": readback_steric_report,
                "nearest_neighbor_distance_validation": readback_nearest_neighbor_validation,
                "atom_count_match": True,
                "composition_match": True,
                "pbc_match": True,
                "finite_coordinates": True,
            },
            "provenance": {
                "builder_api": api,
                "ase_version": dependency_version("ase", "ase"),
                "ase_license": "GNU Lesser General Public License (LGPL)",
                "output_sha256": output_sha256,
                "atom_count": len(atoms),
                "composition": composition_readback,
                "cell_angstrom": atoms.cell.array.tolist(),
                "pbc": atoms.pbc.tolist(),
                "resolved_lattice_constant_angstrom": float(lattice),
                "expected_nearest_neighbor_distance_angstrom": expected_nearest_neighbor_distance,
                "nearest_neighbor_distance_validation": readback_nearest_neighbor_validation,
                "scientific_boundary": "Initial finite geometry only; no topology inference, calculator, relaxation, DFT validation or scientific approval is performed.",
            },
        }
    except Exception as exc:
        temporary.unlink(missing_ok=True)
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION, "plugin": plugin, "status": "FAILED",
            "errors": [f"{type(exc).__name__}: {exc}"],
            "artifacts": [], "provenance": {"ase_version": dependency_version("ase", "ase")},
        }




def validate_finite_metal_cluster_readback(
    output_record: Mapping[str, Any],
    expected_composition: Mapping[str, int],
) -> dict[str, Any]:
    """Independently reopen one extxyz artifact and verify its exact declared composition."""
    errors: list[str] = []
    if not isinstance(output_record, Mapping):
        return {"status": "FAIL", "errors": ["output_record must be a Mapping"]}
    if not isinstance(expected_composition, Mapping) or not expected_composition:
        return {
            "status": "FAIL",
            "errors": ["expected_composition must be an explicit element-count mapping"],
        }
    normalised: dict[str, int] = {}
    for symbol, count in expected_composition.items():
        if (
            not isinstance(symbol, str) or not symbol.strip()
            or isinstance(count, bool) or not isinstance(count, int) or count < 1
        ):
            errors.append("expected_composition must contain an element symbol and positive integer count")
        else:
            normalised[symbol] = count
    if len(normalised) != len(expected_composition) or not normalised:
        errors.append("expected_composition must contain unique explicit element counts")
    if str(output_record.get("format_id") or "") != "extxyz":
        errors.append("generic finite-cluster read-back requires format_id='extxyz'")
    raw_path = output_record.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        errors.append("output_record.path is required")
    if errors:
        return {"status": "FAIL", "errors": errors}

    source_path = Path(raw_path).expanduser()
    if source_path.is_symlink():
        return {"status": "FAIL", "errors": ["output artifact path must not be a symlink"]}
    try:
        resolved = source_path.resolve(strict=True)
    except OSError as exc:
        return {"status": "FAIL", "errors": [f"output artifact is unavailable: {type(exc).__name__}: {exc}"]}
    if not resolved.is_file():
        return {"status": "FAIL", "errors": ["output artifact is not a regular file"]}

    actual_sha = sha256_file(resolved)
    declared_sha = str(output_record.get("sha256") or "").lower()
    if len(declared_sha) != 64 or actual_sha.lower() != declared_sha:
        return {"status": "FAIL", "errors": ["output artifact bytes do not match the declared SHA-256"]}
    declared_size = output_record.get("size_bytes")
    if (
        isinstance(declared_size, bool) or not isinstance(declared_size, int)
        or resolved.stat().st_size != declared_size
    ):
        return {"status": "FAIL", "errors": ["output artifact size_bytes does not match the exact file bytes"]}

    try:
        from ase.io import read
    except ImportError as exc:
        return {"status": "FAIL", "errors": [f"ASE is required for independent read-back: {exc}"]}
    try:
        frames = read(str(resolved), index=":", format="extxyz")
        if not isinstance(frames, list):
            frames = [frames]
        if len(frames) != 1:
            return {
                "status": "FAIL",
                "errors": [f"extxyz output must contain exactly one frame; found {len(frames)}"],
            }
        atoms = frames[0]
        if len(atoms) < 1:
            return {"status": "FAIL", "errors": ["extxyz output contains no atoms"]}
        symbols = atoms.get_chemical_symbols()
        observed = {symbol: symbols.count(symbol) for symbol in sorted(set(symbols))}
        expected = dict(sorted(normalised.items()))
        if observed != expected:
            return {
                "status": "FAIL",
                "errors": [f"read-back composition mismatch: expected {expected}, found {observed}"],
                "observed_composition": observed,
            }
        import numpy as np
        positions = np.asarray(atoms.get_positions(), dtype=float)
        cell = np.asarray(atoms.cell.array, dtype=float)
        if not np.isfinite(positions).all() or not np.isfinite(cell).all():
            return {"status": "FAIL", "errors": ["read-back coordinates or cell contain non-finite values"]}
        pbc = [bool(value) for value in atoms.pbc.tolist()]
        if any(pbc):
            return {"status": "FAIL", "errors": ["isolated finite-cluster output must be non-periodic"]}
        return {
            "status": "PASS",
            "validator_id": "validate_finite_metal_cluster_readback",
            "output_sha256": actual_sha,
            "output_size_bytes": resolved.stat().st_size,
            "frame_count": 1,
            "atom_count": len(atoms),
            "composition": observed,
            "coordinates_finite": True,
            "cell_finite": True,
            "pbc": pbc,
            "scientific_approval": False,
        }
    except Exception as exc:
        return {
            "status": "FAIL",
            "errors": [f"independent extxyz read-back failed: {type(exc).__name__}: {exc}"],
        }



def build_finite_metal_cluster_registered(
    *, recipe: Mapping[str, Any], output_path: str | Path
) -> dict[str, Any]:
    """Registry adapter for the generic unary finite-cluster ASE constructor.

    The model recipe retains the declared operation parameters and exact model
    composition. No project chemistry, geometry, or element is inferred here.
    """
    if not isinstance(recipe, Mapping):
        return decision_result("finite-cluster ModelRecipe must be a Mapping", plugin="ase_finite_metal_cluster")

    def find_parameters(value: Any) -> Mapping[str, Any] | None:
        if isinstance(value, Mapping):
            operation = str(value.get("operation_id") or value.get("operation") or "")
            parameters = value.get("parameters")
            if operation == "build_finite_metal_cluster" and isinstance(parameters, Mapping):
                return parameters
            for child in value.values():
                found = find_parameters(child)
                if found is not None:
                    return found
        elif isinstance(value, list):
            for child in value:
                found = find_parameters(child)
                if found is not None:
                    return found
        return None

    parameters = find_parameters(recipe)
    if parameters is None:
        for key in ("builder_parameters", "finite_cluster_parameters"):
            candidate = recipe.get(key)
            if isinstance(candidate, Mapping):
                parameters = candidate
                break
    if parameters is None and {
        "shape", "element", "lattice_constant_angstrom"
    }.issubset(recipe):
        parameters = recipe
    if not isinstance(parameters, Mapping):
        return decision_result(
            "ModelRecipe must provide one registered finite-cluster construction step with explicit parameters",
            plugin="ase_finite_metal_cluster",
        )

    build_request = dict(parameters)
    model_composition = recipe.get("composition")
    if not isinstance(model_composition, Mapping):
        target = recipe.get("target_definition") or recipe.get("target")
        if isinstance(target, Mapping):
            model_composition = target.get("composition")
    if isinstance(model_composition, Mapping):
        build_request.setdefault("expected_composition", dict(model_composition))
    result = build_finite_metal_cluster(build_request, output_path=output_path)
    artifacts = result.get("artifacts") if isinstance(result, Mapping) else None
    if result.get("status") == "STRUCTURE_BUILT_FOR_REVIEW" and isinstance(artifacts, list) and artifacts:
        if isinstance(artifacts[0], Mapping):
            result = dict(result)
            output_record = dict(artifacts[0])
            output_record["path"] = str(Path(output_path).expanduser().resolve())
            output_record["format_id"] = "extxyz"
            result["output_record"] = output_record
            expected_composition = build_request.get("expected_composition")
            if isinstance(expected_composition, Mapping):
                receipt = validate_finite_metal_cluster_readback(
                    output_record, expected_composition,
                )
                result["validation_receipt"] = receipt
                if receipt.get("status") != "PASS":
                    return {
                        **result,
                        "status": "FAILED",
                        "errors": list(receipt.get("errors") or ["generic finite-cluster read-back failed"]),
                    }
    return result


def build_molecule_conformer_from_smiles(
    smiles: str,
    *,
    random_seed: int,
    output_path: str | Path,
    optimize: bool = False,
    force_field: str | None = None,
) -> dict[str, Any]:
    """Optional organic conformer entry point using RDKit ETKDG; no metal chemistry."""
    if not isinstance(smiles, str) or not smiles.strip():
        return decision_result("SMILES must be explicit", plugin="rdkit_conformer")
    if isinstance(random_seed, bool) or not isinstance(random_seed, int) or random_seed <= 0:
        return decision_result("random_seed must be an explicit positive integer", plugin="rdkit_conformer")
    if type(optimize) is not bool:
        return decision_result("optimize must explicitly be true or false", plugin="rdkit_conformer")
    if optimize and force_field not in {"MMFF94", "UFF"}:
        return decision_result("force_field must explicitly be MMFF94 or UFF when optimize=true", plugin="rdkit_conformer")
    try:
        from rdkit import Chem, rdBase
        from rdkit.Chem import AllChem, Descriptors
        molecule = Chem.MolFromSmiles(smiles)
        if molecule is None:
            return decision_result("SMILES could not be parsed by RDKit", plugin="rdkit_conformer")
        molecule = Chem.AddHs(molecule)
        params = AllChem.ETKDGv3()
        params.randomSeed = int(random_seed)
        conformer_id = AllChem.EmbedMolecule(molecule, params)
        if conformer_id < 0:
            return {
                "schema_version": PLUGIN_SCHEMA_VERSION,
                "plugin": "rdkit_conformer",
                "status": "FAILED",
                "errors": ["RDKit ETKDG failed to generate a conformer"],
            }
        optimization = None
        if optimize:
            if force_field == "MMFF94":
                props = AllChem.MMFFGetMoleculeProperties(molecule)
                if props is None:
                    return decision_result("MMFF94 parameters are unavailable for this molecule; choose an explicitly supported force field", plugin="rdkit_conformer")
                optimization = {"force_field": force_field, "return_code": AllChem.MMFFOptimizeMolecule(molecule, mmffVariant="MMFF94")}
            else:
                if not AllChem.UFFHasMolecule(molecule):
                    return decision_result("UFF parameters are unavailable for this molecule", plugin="rdkit_conformer")
                optimization = {"force_field": force_field, "return_code": AllChem.UFFOptimizeMolecule(molecule)}
        from ase import Atoms
        from ase.io import write
        conformer = molecule.GetConformer(conformer_id)
        coordinates = conformer.GetPositions()
        symbols = [atom.GetSymbol() for atom in molecule.GetAtoms()]
        atoms = Atoms(symbols=symbols, positions=coordinates)
        target = Path(output_path).expanduser().resolve()
        os.makedirs(_win_long_path(target.parent), exist_ok=True)
        write(str(_win_long_path(target)), atoms, format="extxyz")
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": "rdkit_conformer",
            "status": "STRUCTURE_BUILT_FOR_REVIEW",
            "structure": ase_structure_mapping(
                atoms,
                structure_type="molecule/conformer",
                metadata={
                    "smiles": Chem.MolToSmiles(Chem.RemoveHs(molecule)),
                    "random_seed": random_seed,
                    "conformer_id": conformer_id,
                    "optimization": optimization,
                    "warning": "A conformer is a starting geometry; it is not a conformer ensemble or a validated transition-metal coordination structure.",
                },
            ),
            "artifacts": [artifact_record(target, target.parent)],
            "provenance": {
                "rdkit_version": rdBase.rdkitVersion,
                "ase_version": dependency_version("ase", "ase"),
                "molecular_weight_amu": float(Descriptors.MolWt(Chem.RemoveHs(molecule))),
                "random_seed": random_seed,
            },
        }
    except Exception as exc:
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": "rdkit_conformer",
            "status": "FAILED",
            "errors": [f"{type(exc).__name__}: {exc}"],
        }
