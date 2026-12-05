"""Thin, lazy adapters for Agent A engine planners and Agent C model plugins."""
from __future__ import annotations
from pathlib import Path
from typing import Any, Mapping


def engine_planning(request: Mapping[str, Any]) -> dict:
    from .engines import build_engine_planning, evaluate_qc
    planning = build_engine_planning(dict(request))
    return {
        "capability_route": planning["capability_route"],
        "method_plan": planning["method_plan"],
        "resource_plan": planning["resource_plan"],
        "qc_contract": planning["qc_contract"],
        "qc_evaluator": evaluate_qc,
        "engine_planning_contract": {
            "interface": planning.get("interface"),
            "creates_calculation_plan": planning.get("creates_calculation_plan", False),
            "submits_or_executes_calculation": planning.get("submits_or_executes_calculation", False),
        },
    }


def structure_route(model_type: str) -> dict:
    from pipeline_contracts.model_plugins.structure import get_model_plugin_route
    return get_model_plugin_route(model_type)


def run_structure_plugin(operation: str, arguments: Mapping[str, Any],
                         output_dir: str | Path | None = None) -> dict:
    from pipeline_contracts.model_plugins.structure import (
        load_structure_model, build_explicit_solvent_box, build_neb_initial_path,
        build_supercell, generate_slabs, find_adsorption_sites, build_adsorbate_candidates,
        build_molecule_conformer_from_smiles, build_finite_metal_cluster,
        build_explicit_coordination_complex,
        assemble_source_backed_fragments,
        generate_rigid_body_placement_seeds,
        run_constrained_minima_hopping,
        build_selected_finite_cluster_candidate,
        validate_selected_finite_cluster_candidate_readback,
    )
    args = dict(arguments)
    validator_operations = {
        "validate_source_structure_provenance",
        "validate_fragment_atom_provenance",
        "validate_coordination_topology",
        "validate_candidate_geometry",
        "validate_candidate_topology",
        "validate_geometry_report_lineage",
        "validate_topology_report_lineage",
        "validate_finite_cluster_build_readback",
    }
    if operation in validator_operations:
        # Dispatch validators lazily through this same registry. They reopen
        # source bytes and Builder outputs; Builder self-reported PASS is not
        # accepted as independent validation evidence.
        from . import structure_validators
        validator = getattr(structure_validators, operation)
        return validator(args, output_dir=output_dir)
    if operation == "load_structure_model":
        source = args["source"]
        if not isinstance(source, Mapping):
            raise TypeError("structure source must be a Mapping")
        artifact_id = source.get("artifact_id")
        artifact_sha = source.get("artifact_sha256")
        if (artifact_id is None) != (artifact_sha is None):
            raise ValueError("registered Artifact source requires both artifact_id and artifact_sha256")
        minimal_source = {"path": source["path"], "sha256": source["sha256"]}
        mapping = load_structure_model(minimal_source, structure_type=args.get("structure_type", "atomistic"))
        verified_sha = str((mapping.get("source") or {}).get("sha256") or "").lower()
        if artifact_id is not None:
            if not str(artifact_id).strip() or str(artifact_sha).lower() != verified_sha:
                raise ValueError("registered Artifact identity SHA does not match the verified structure bytes")
            mapping.setdefault("source", {}).update({
                "artifact_id": str(artifact_id), "artifact_sha256": verified_sha,
            })
        mapping.setdefault("plugin", "ase.structure_loader")
        mapping.setdefault("plugin_schema_version", "1.0.0")
        return mapping
    if operation == "build_explicit_coordination_complex":
        if output_dir is None:
            raise ValueError("explicit coordination-complex generation requires an explicit output directory")
        output = Path(output_dir) / "stk_coordination_complex.extxyz"
        context = args.get("model_recipe_context")
        context = dict(context) if isinstance(context, Mapping) else {}
        args["model_recipe_context"] = {
            "recipe_id": context.get("recipe_id"),
            "data_classification": context.get("data_classification", "UNSPECIFIED"),
        }
        return build_explicit_coordination_complex(args, output_path=output)
    if operation == "assemble_fragment_topology":
        if output_dir is None:
            raise ValueError("source-backed STK fragment assembly requires an explicit output directory")
        recipe = args.get("recipe") if isinstance(args.get("recipe"), Mapping) else args
        return assemble_source_backed_fragments(recipe, output_dir)
    if operation == "generate_multi_start_configurations":
        if output_dir is None:
            raise ValueError("rigid-body placement requires an explicit output directory")
        return generate_rigid_body_placement_seeds(
            args["structure_source"], args["topology"], output_dir,
            placement_count=args["placement_count"],
            random_seed=args["random_seed"],
            minimum_nonbonded_distance_angstrom=args["minimum_nonbonded_distance_angstrom"],
        )
    if operation == "run_constrained_global_exploration":
        if output_dir is None:
            raise ValueError("constrained global exploration requires an explicit output directory")
        return run_constrained_minima_hopping(
            args["structure_source"], args["topology"], args["config"], output_dir,
            calculator=args["calculator"],
            calculator_provenance=args["calculator_provenance"],
        )
    if operation == "build_selected_finite_cluster_candidate":
        if output_dir is None:
            raise ValueError("selected finite-cluster generation requires an explicit output directory")
        request = args.get("build_request") if isinstance(args.get("build_request"), Mapping) else args
        return build_selected_finite_cluster_candidate(request, output_dir=output_dir)
    if operation == "validate_selected_finite_cluster_candidate_readback":
        if output_dir is None:
            raise ValueError("selected finite-cluster read-back validation requires an explicit output directory")
        return validate_selected_finite_cluster_candidate_readback(args, output_dir=output_dir)
    if operation == "build_finite_metal_cluster":
        if output_dir is None:
            raise ValueError("finite metal cluster generation requires an explicit output directory")
        output = Path(output_dir) / "ase_finite_metal_cluster.extxyz"
        return build_finite_metal_cluster(args, output_path=output)
    if operation == "build_explicit_solvent_box":
        if output_dir is None:
            raise ValueError("Packmol requires an explicit output directory")
        return build_explicit_solvent_box(args.get("recipe", {}), output_dir,
                                          packmol_executable=args.get("packmol_executable"))
    if operation == "build_neb_initial_path":
        if output_dir is None:
            raise ValueError("ASE IDPP requires an explicit output directory")
        return build_neb_initial_path(args.get("initial_structure", {}),
                                      args.get("final_structure", {}),
                                      args.get("recipe", {}), output_dir)
    if operation == "build_supercell":
        return build_supercell(args.get("source", {}), args.get("supercell_matrix"))
    if operation == "generate_slabs":
        return generate_slabs(args.get("source", {}), args.get("recipe", {}))
    if operation == "find_adsorption_sites":
        return find_adsorption_sites(args.get("slab_source", {}), args.get("recipe", {}))
    if operation == "build_adsorbate_candidates":
        return build_adsorbate_candidates(args.get("slab_source", {}),
                                          args.get("adsorbate_mapping", {}), args.get("recipe", {}))
    if operation == "build_molecule_conformer_from_smiles":
        if output_dir is None:
            raise ValueError("RDKit conformer generation requires an explicit output directory")
        output = Path(output_dir) / str(args.get("output_name") or "conformer.extxyz")
        return build_molecule_conformer_from_smiles(
            args.get("smiles", ""), random_seed=args.get("random_seed"),
            output_path=output, optimize=args.get("optimize", False),
            force_field=args.get("force_field"),
        )
    raise ValueError(f"unregistered structure plugin operation: {operation}")


def plugin_capability_status(route: Mapping[str, Any]) -> str:
    status = str(route.get("status") or "").upper()
    if status in {"UNSUPPORTED", "NOT_SUPPORTED", "NOT_INTEGRATED"}:
        return "UNSUPPORTED"
    if status in {"PLANNABLE_ONLY", "AVAILABLE_FOR_PLANNING"}:
        return "PLANNABLE_ONLY"
    if status in {"SUPPORTED", "AVAILABLE", "READY", "INTEGRATED"}:
        return "READY"
    return "UNSUPPORTED"



class ModelPluginRegistry:
    """Single registry facade for existing structure routes and operation declarations."""

    def route(self, model_type: str) -> dict:
        return structure_route(model_type)

    def operation_descriptors(self, model_type: str | None = None) -> list[dict]:
        from pipeline_contracts.model_plugins.structure import structure_operation_descriptors
        return structure_operation_descriptors(model_type)

    def operation_policy_descriptors(self, operation_id: str | None = None) -> list[dict]:
        from pipeline_contracts.model_plugins.structure import list_operation_descriptors
        return list_operation_descriptors(operation_id)

    def operation_policy_descriptor(self, operation_id: str, descriptor_version: str | None = None) -> dict:
        from pipeline_contracts.model_plugins.structure import load_operation_descriptor
        return load_operation_descriptor(operation_id, descriptor_version)

    def query_operations(
        self, model_type: str, *, elements: list[str] | None = None,
        geometry: str | None = None, platform: str | None = None,
        composition: Mapping[str, int] | None = None,
        decision_basis: str | None = None,
    ) -> dict:
        """Return applicable declarations and explicit rejection reasons.

        Unknown applicability is not treated as a match. PLANNABLE_ONLY routes
        remain visible as blocked candidates, never as executable providers.
        """
        descriptors = self.operation_descriptors(model_type)
        selected, rejected = [], []
        for descriptor in descriptors:
            # Independent validators are invokable by operation ID but are not
            # alternative geometry providers and must not appear as build routes.
            if descriptor.get("operation_type") == "independent_validation":
                continue
            reasons = []
            input_names = {
                str(item.get("input_name") or "")
                for item in (descriptor.get("input_contract") or [])
                if isinstance(item, Mapping)
            }
            owner_generation_descriptor = {
                "owner_approved_builder_parameters", "owner_decision_records",
                "project_run_binding",
            }.issubset(input_names)
            if decision_basis == "OWNER_APPROVED_BUILDER_GENERATION":
                if not owner_generation_descriptor:
                    reasons.append(
                        "descriptor does not declare the Owner-approved builder-generation input contract"
                    )
            elif decision_basis is None and owner_generation_descriptor:
                reasons.append(
                    "Owner-approved builder-generation descriptor requires an explicit decision_basis"
                )
            elif decision_basis not in {None, "OWNER_APPROVED_BUILDER_GENERATION"}:
                reasons.append(f"unsupported decision basis {decision_basis!r}")
            families = descriptor.get("model_families") or []
            if model_type not in families:
                reasons.append("model family is not declared")
            supported = descriptor.get("supported_elements") or {}
            if elements:
                declared = set(supported.get("elements") or [])
                if supported.get("status") != "VERIFIED" or not set(elements).issubset(declared):
                    reasons.append("element applicability is not verified for the requested elements")
            geometries = descriptor.get("geometry_types") or []
            if geometry and geometry not in geometries:
                reasons.append(f"geometry {geometry!r} is not declared")
            supported_compositions = descriptor.get("supported_compositions")
            if supported_compositions is not None:
                requested = dict(composition) if isinstance(composition, Mapping) else None
                declared = [dict(item) for item in supported_compositions if isinstance(item, Mapping)]
                if requested is not None and requested not in declared:
                    reasons.append("exact composition is not in the verified supported-composition set")
            platforms = descriptor.get("platforms") or []
            if platform and (platforms == ["NOT_ASSESSED"] or platform not in platforms):
                reasons.append(f"platform applicability for {platform!r} is not verified")
            verified_scopes = descriptor.get("verified_scopes")
            if verified_scopes is not None:
                scope_matches = [
                    scope for scope in verified_scopes
                    if isinstance(scope, Mapping)
                    and scope.get("geometry") == geometry
                    and isinstance(composition, Mapping)
                    and dict(scope.get("composition") or {}) == dict(composition)
                    and isinstance(elements, list)
                    and elements == [scope.get("element")]
                ]
                if len(scope_matches) != 1:
                    reasons.append("exact element/composition/geometry scope is not verified")
                if descriptor.get("integration_status") != "VERIFIED_FOR_SCOPE" or descriptor.get("execution_status") != "AVAILABLE":
                    reasons.append("verified implementation scope is not available for execution")
            if reasons:
                rejected.append({
                    "operation_id": descriptor.get("operation_id"),
                    "capability_id": descriptor.get("capability_id"),
                    "reason": "; ".join(reasons),
                })
            else:
                selected_row = dict(descriptor)
                if supported_compositions is not None and composition is None:
                    # Pre-composition planning may see the route, but this is
                    # not authority to execute it for an unknown composition.
                    selected_row["query_scope_status"] = "COMPOSITION_UNRESOLVED_PLANNING_ONLY"
                    selected_row["query_execution_eligible"] = False
                selected.append(selected_row)
        return {"selected": selected, "rejected": rejected}

    def invoke(self, operation: str, arguments: Mapping[str, Any],
               output_dir: str | Path | None = None) -> dict:
        return run_structure_plugin(operation, arguments, output_dir)


MODEL_PLUGIN_REGISTRY = ModelPluginRegistry()
