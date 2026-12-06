"""Reusable structure preparation, input intake and Builder capability plugins."""
from .adapters import (
    ase_to_pymatgen, build_adsorbate_candidates, build_finite_metal_cluster,
    validate_finite_metal_cluster_readback,
    build_molecule_conformer_from_smiles, build_supercell, find_adsorption_sites,
    generate_slabs, get_model_plugin_route, load_structure_model, plugin_routes,
    pymatgen_to_ase, structure_operation_descriptors,
)
from .selected_finite_cluster import (
    build_selected_finite_cluster_candidate,
    validate_selected_finite_cluster_candidate_readback,
)
from .operation_policy import (
    OperationDescriptorNotFound, list_operation_descriptors, load_operation_descriptor,
    materialize_operation_parameters, operation_descriptor_ref, validate_operation_descriptor_provenance,
)
from .neb import build_neb_initial_path
from .supported_cluster import (
    AdsorptionBuildResult, AdsorptionCandidate, AdsorbateVariantResult, FragmentSlice,
    adsorb_on_supported_cluster, classify_cluster_sites, derive_adsorbate_variant,
    export_sub_hessian_mask, slice_fragments_fixed_grid,
)
from .solvent import build_explicit_solvent_box
from .coordination_complex import (
    CoordinationComplexBuildResult, CoordinationComplexInputError,
    CoordinationComplexRecipe, build_explicit_coordination_complex,
    validate_coordination_complex_recipe,
)
from .fragment_search import (
    assemble_source_backed_fragments, generate_rigid_body_placement_seeds,
    run_constrained_minima_hopping,
)
from .controlled_docking import (
    ControlledDockingError, OptionalCalculatorUnavailable,
    dock_finite_cluster_on_support, pre_relax_and_filter_candidates,
)
from .structure_plugin_registry import StructurePluginRegistry, STRUCTURE_PLUGIN_REGISTRY
from .user_supplied_structure import (
    StructureArtifact, StructureInput, StructureInputError,
    bind_user_supplied_structure, import_user_supplied_structure,
    intake_validate_and_bind_structure, validate_structure_artifact,
)
from .data_analysis_artifact_bridge import (
    StructureArtifactBridgeError, StructureDataAnalysisArtifactRegistrar,
    make_structure_artifact_registrar,
)

__all__ = [
    "OperationDescriptorNotFound", "list_operation_descriptors", "load_operation_descriptor",
    "materialize_operation_parameters", "operation_descriptor_ref", "validate_operation_descriptor_provenance",
    "build_selected_finite_cluster_candidate", "validate_selected_finite_cluster_candidate_readback",
    "CoordinationComplexBuildResult", "CoordinationComplexInputError", "CoordinationComplexRecipe",
    "StructureArtifact", "StructureInput", "StructureInputError",
    "StructureArtifactBridgeError", "StructureDataAnalysisArtifactRegistrar", "make_structure_artifact_registrar",
    "StructurePluginRegistry", "STRUCTURE_PLUGIN_REGISTRY",
    "bind_user_supplied_structure", "import_user_supplied_structure",
    "intake_validate_and_bind_structure", "validate_structure_artifact",
    "ase_to_pymatgen", "assemble_source_backed_fragments", "build_explicit_coordination_complex",
    "build_adsorbate_candidates", "build_finite_metal_cluster", "build_explicit_solvent_box",
    "build_molecule_conformer_from_smiles", "validate_finite_metal_cluster_readback",
    "build_neb_initial_path", "build_supercell",
    "find_adsorption_sites", "generate_rigid_body_placement_seeds", "get_model_plugin_route",
    "load_structure_model", "plugin_routes", "pymatgen_to_ase", "run_constrained_minima_hopping",
    "structure_operation_descriptors", "validate_coordination_complex_recipe",
    "AdsorptionBuildResult", "AdsorptionCandidate", "AdsorbateVariantResult", "FragmentSlice",
    "adsorb_on_supported_cluster", "classify_cluster_sites", "derive_adsorbate_variant",
    "export_sub_hessian_mask", "slice_fragments_fixed_grid",
    "ControlledDockingError", "OptionalCalculatorUnavailable",
    "dock_finite_cluster_on_support", "pre_relax_and_filter_candidates",
]
