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
        validate_finite_metal_cluster_readback,
        build_explicit_coordination_complex,
        assemble_source_backed_fragments,
        generate_rigid_body_placement_seeds,
        run_constrained_minima_hopping,
        build_selected_finite_cluster_candidate,
        validate_selected_finite_cluster_candidate_readback,
        dock_finite_cluster_on_support, pre_relax_and_filter_candidates,
        adsorb_on_supported_cluster, derive_adsorbate_variant,
        slice_fragments_fixed_grid, export_sub_hessian_mask,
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
        "validate_valence_electron_spin_parity",
        "validate_structure_operation_output",
        "validate_docked_candidate_set",
        "validate_topology_preservation_report",
    }
    if operation in validator_operations:
        # Dispatch validators lazily through this same registry. They reopen
        # source bytes and Builder outputs; Builder self-reported PASS is not
        # accepted as independent validation evidence.
        from . import structure_validators
        validator = getattr(structure_validators, operation)
        return validator(args, output_dir=output_dir)

    if operation == "dock_finite_cluster_on_support":
        return dock_finite_cluster_on_support(
            args["support_structure"], args["cluster_structure"], args["n_candidates"],
            distance_range_angstrom=args["distance_range_angstrom"],
            forbidden_pair_min_distance=args.get("forbidden_pair_min_distance"),
            minimum_interfragment_distance_angstrom=args.get("minimum_interfragment_distance_angstrom", 0.8),
            random_seed=args.get("random_seed", 0),
            max_attempts_per_candidate=args.get("max_attempts_per_candidate", 200),
            duplicate_rmsd_tolerance_angstrom=args.get("duplicate_rmsd_tolerance_angstrom", 0.05),
        )
    if operation == "pre_relax_and_filter_candidates":
        return pre_relax_and_filter_candidates(
            args["candidate_set"], topology=args["topology"],
            calculator=args.get("calculator"), calculator_name=args.get("calculator_name"),
            calculator_options=args.get("calculator_options"),
            calculator_factory=args.get("calculator_factory"),
            fmax=args.get("fmax", 0.05), max_steps=args.get("max_steps", 200),
            n_keep=args.get("n_keep", 10),
            minimum_selected_candidates=args.get("minimum_selected_candidates", 1),
            selection_policy=args.get("selection_policy", "structural_diversity"),
            rmsd_threshold_angstrom=args.get("rmsd_threshold_angstrom", 0.15),
            coordination_fingerprint_cutoff_angstrom=args.get("coordination_fingerprint_cutoff_angstrom", 3.0),
            bond_stretch_factor=args.get("bond_stretch_factor", 1.6),
            bond_tolerance_angstrom=args.get("bond_tolerance_angstrom", 0.35),
            topology_failure_policy=args.get("topology_failure_policy", "reject"),
            optimizer_name=args.get("optimizer_name", "BFGS"),
            maxstep_angstrom=args.get("maxstep_angstrom", 0.05),
            min_interatomic_distance_angstrom=args.get("min_interatomic_distance_angstrom", 0.75),
            relaxer=args.get("relaxer"),
        )
    def _complete_adsorbate_mapping(atoms, mapping, *, source_count, prefix):
        arrays = dict(mapping.get("arrays") or {})
        total = len(atoms)
        roles = [str(value) for value in atoms.get_array("role")] if "role" in atoms.arrays else []
        if len(roles) < source_count:
            raise ValueError("adsorbate structure must preserve source atom roles")
        roles = roles[:source_count] + ["adsorbate"] * (total - source_count)
        arrays["role"] = roles

        fragment_ids = [str(value) for value in arrays.get("fragment_id", [])]
        if len(fragment_ids) != total:
            if len(fragment_ids) < source_count:
                fragment_ids = fragment_ids[:source_count]
                fragment_ids.extend(["source"] * (source_count - len(fragment_ids)))
            else:
                fragment_ids = fragment_ids[:source_count]
            fragment_ids.extend(["adsorbate"] * (total - source_count))
        else:
            for index in range(source_count, total):
                fragment_ids[index] = "adsorbate"
        arrays["fragment_id"] = fragment_ids

        atom_ids = [str(value) for value in arrays.get("atom_id", [])]
        if len(atom_ids) < source_count or any(not item.strip() for item in atom_ids[:source_count]) or len(set(atom_ids[:source_count])) != source_count:
            atom_ids = [f"{prefix}:source:{index:06d}" for index in range(source_count)]
        else:
            atom_ids = atom_ids[:source_count]
        atom_ids.extend(
            f"{prefix}:adsorbate:{index:06d}"
            for index in range(total - len(atom_ids))
        )
        if len(atom_ids) != total or len(set(atom_ids)) != total:
            raise ValueError("adsorbate structure atom_id values must be complete and unique")
        arrays["atom_id"] = atom_ids
        prior_mask = list(arrays.get("adsorbate_mask") or [])
        if len(prior_mask) < source_count:
            prior_mask = [False] * source_count
        else:
            prior_mask = [bool(value) for value in prior_mask[:source_count]]
        prior_mask.extend([True] * (total - source_count))
        arrays["adsorbate_mask"] = prior_mask
        mapping["arrays"] = arrays
        return mapping

    if operation in {"adsorb_on_supported_cluster", "derive_adsorbate_variant", "slice_fragments_fixed_grid"}:
        from pipeline_contracts.model_plugins.structure.core import atoms_from_mapping, ase_structure_mapping, write_json
        def _as_atoms(value, label):
            if isinstance(value, Mapping):
                return atoms_from_mapping(value)
            if hasattr(value, "get_positions") and hasattr(value, "get_chemical_symbols"):
                return value
            raise TypeError(f"{label} must be an ASE Atoms object or a StructureMapping")
        if operation == "adsorb_on_supported_cluster":
            build = adsorb_on_supported_cluster(
                _as_atoms(args["structure"], "structure"), args["adsorbate_template"],
                anchor_index=args.get("anchor_index"),
                orientation_vector=args.get("orientation_vector"),
                required_site_classes=args.get("required_site_classes"),
                max_candidates=args.get("max_candidates"),
                bond_length_angstrom=args.get("bond_length_angstrom", 1.8),
                coordination_cutoff_angstrom=args.get("coordination_cutoff_angstrom", 3.2),
                interface_height_angstrom=args.get("interface_height_angstrom", 2.6),
                interface_contact_angstrom=args.get("interface_contact_angstrom", 2.8),
                top_height_tolerance_angstrom=args.get("top_height_tolerance_angstrom", 1.0),
                edge_max_coordination=args.get("edge_max_coordination", 5),
                collision_scale=args.get("collision_scale", 0.72),
                minimum_separation_angstrom=args.get("minimum_separation_angstrom", 0.75),
            )
            result = {
                "operation_id": operation,
                "status": "ADSORPTION_CANDIDATES_READY" if build.candidates else "NO_ADSORPTION_CANDIDATES",
                "required_site_classes": dict(build.required_site_classes),
                "site_records": list(build.site_records),
                "candidates": [
                    {"candidate_id": f"adsorption-{index:03d}",
                     "site_index": int(candidate.site_index),
                     "site_class": candidate.site_class,
                     "height_angstrom": float(candidate.height_angstrom),
                     "coordination_number": int(candidate.coordination_number),
                     "structure": _complete_adsorbate_mapping(
                         candidate.atoms,
                         ase_structure_mapping(candidate.atoms),
                         source_count=len(_as_atoms(args["structure"], "structure")),
                         prefix=f"adsorption-{index:03d}",
                     )}
                    for index, candidate in enumerate(build.candidates)
                ],
                "approval": {"scientific_approval": False, "production_ready": False},
            }
        elif operation == "derive_adsorbate_variant":
            derived = derive_adsorbate_variant(
                _as_atoms(args["optimized_structure"], "optimized_structure"),
                args["adsorbate_indices"], args["target_atom"], args["functional_group"],
                anchor_index=args.get("anchor_index"),
                orientation_vector=args.get("orientation_vector"),
                bond_length_angstrom=args.get("bond_length_angstrom", 1.1),
                bond_angle_degrees=args.get("bond_angle_degrees", 109.5),
                reference_atom_index=args.get("reference_atom_index"),
                local_environment_cutoff_angstrom=args.get("local_environment_cutoff_angstrom", 2.4),
                direction_samples=args.get("direction_samples", 96),
                collision_scale=args.get("collision_scale", 0.72),
                minimum_separation_angstrom=args.get("minimum_separation_angstrom", 0.65),
            )
            derived_mapping = _complete_adsorbate_mapping(
                derived.atoms,
                ase_structure_mapping(derived.atoms),
                source_count=len(_as_atoms(args["optimized_structure"], "optimized_structure")),
                prefix="derived-variant",
            )
            result = {
                "operation_id": operation, "status": "DERIVED_VARIANT_READY",
                "structure": derived_mapping,
                "adsorbate_indices": list(derived.adsorbate_indices),
                "target_index": int(derived.target_index),
                "addition_direction": list(derived.addition_direction),
                "approval": {"scientific_approval": False, "production_ready": False},
            }
        else:
            fragments = slice_fragments_fixed_grid(
                _as_atoms(args["structure"], "structure"),
                group_by=args.get("group_by"),
                grid_parameters=args["grid_parameters"],
                include_groups=args.get("include_groups"),
                cell_angstrom=args.get("cell_angstrom"),
            )
            result = {
                "operation_id": operation, "status": "FRAGMENTS_SLICED",
                "fragments": {
                    key: {"fragment_id": value.fragment_id,
                          "source_indices": list(value.source_indices),
                          "structure": ase_structure_mapping(value.atoms),
                          "cp2k_input_contract": dict(value.cp2k_input_contract)}
                    for key, value in fragments.items()
                },
            }
        if output_dir is not None:
            write_json(Path(output_dir) / f"{operation}.json", result)
        return result
    if operation == "export_sub_hessian_mask":
        from pipeline_contracts.model_plugins.structure.core import atoms_from_mapping
        structure = args["structure"]
        if isinstance(structure, Mapping):
            structure = atoms_from_mapping(structure)
        output_path = args.get("output_path")
        if output_dir is not None and output_path is None:
            output_path = Path(output_dir) / "sub_hessian_mask.json"
        result = export_sub_hessian_mask(
            structure, adsorbate_role=args.get("adsorbate_role", "adsorbate"),
            output_path=output_path,
        )
        result["operation_id"] = operation
        result["status"] = "SUB_HESSIAN_MASK_EXPORTED"
        return result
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
    if operation == "validate_finite_metal_cluster_readback":
        return validate_finite_metal_cluster_readback(
            args.get("output_record", {}),
            args.get("expected_composition", {}),
        )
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
            if descriptor.get("operation_type") in {
                "independent_validation", "selected_candidate_execution",
            }:
                continue
            reasons = []
            families = descriptor.get("model_families") or []
            if model_type not in families:
                reasons.append("model family is not declared")
            supported = descriptor.get("supported_elements") or {}
            if elements:
                declared = set(supported.get("elements") or [])
                if (
                    supported.get("status") != "VERIFIED"
                    or ("*" not in declared and not set(elements).issubset(declared))
                ):
                    reasons.append("element applicability is not verified for the requested elements")
            geometries = descriptor.get("geometry_types") or []
            if geometry and geometry not in geometries:
                reasons.append(f"geometry {geometry!r} is not declared")
            supported_compositions = descriptor.get("supported_compositions")
            composition_policy = str(descriptor.get("composition_scope_policy") or "EXACT_DECLARED")
            if composition_policy == "UNARY_RUNTIME_COMPOSITION":
                requested = dict(composition) if isinstance(composition, Mapping) else None
                declared_elements = set(supported.get("elements") or [])
                if "*" not in declared_elements:
                    reasons.append("generic unary composition capability does not declare runtime element scope")
                elif requested is None:
                    # Keep the generic Builder visible to the semantic compiler
                    # before composition resolution, but explicitly non-executable.
                    if elements and len(elements) != 1:
                        reasons.append("generic finite-cluster route requires one element")
                    else:
                        pass
                elif len(requested) != 1:
                    reasons.append("generic finite-cluster route requires one explicit unary composition")
                else:
                    element = next(iter(requested))
                    try:
                        from ase.data import atomic_numbers
                    except ImportError:
                        reasons.append("ASE is unavailable for generic element-symbol validation")
                    else:
                        if element not in atomic_numbers or atomic_numbers[element] <= 0:
                            reasons.append("element is not a valid ASE chemical symbol")
                    if elements is not None and (len(elements) != 1 or elements[0] != element):
                        reasons.append("element selector must exactly match the explicit unary composition")
                if descriptor.get("composition_applicability_status") != "VERIFIED_FOR_SCOPE":
                    reasons.append("generic unary composition policy is not verified for this operation")
            elif supported_compositions is not None:
                requested = dict(composition) if isinstance(composition, Mapping) else None
                declared = [dict(item) for item in supported_compositions if isinstance(item, Mapping)]
                if requested is not None and requested not in declared:
                    reasons.append("exact composition is not in the verified supported-composition set")
            # An element selector must describe exactly the requested
            # composition; never let a different element inherit another
            # element's verified scope.
            if (
                elements and isinstance(composition, Mapping)
                and set(elements) != set(composition)
            ):
                reasons.append("element selector does not match the exact composition")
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
                if composition_policy == "UNARY_RUNTIME_COMPOSITION" and composition is None:
                    # Pre-composition planning may see the route, but this is
                    # not authority to execute it for an unknown composition.
                    selected_row["query_scope_status"] = "COMPOSITION_UNRESOLVED_PLANNING_ONLY"
                    selected_row["query_execution_eligible"] = False
                elif supported_compositions is not None and composition is None:
                    selected_row["query_scope_status"] = "COMPOSITION_UNRESOLVED_PLANNING_ONLY"
                    selected_row["query_execution_eligible"] = False
                elif composition_policy == "UNARY_RUNTIME_COMPOSITION":
                    selected_row["query_scope_status"] = "COMPOSITION_MATCHED"
                    selected_row["query_execution_eligible"] = True
                selected.append(selected_row)
        return {"selected": selected, "rejected": rejected}

    def invoke(self, operation: str, arguments: Mapping[str, Any],
               output_dir: str | Path | None = None) -> dict:
        return run_structure_plugin(operation, arguments, output_dir)


MODEL_PLUGIN_REGISTRY = ModelPluginRegistry()
