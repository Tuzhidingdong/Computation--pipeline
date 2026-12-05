from __future__ import annotations

from pipeline_contracts.model_plugins.structure import (
    STRUCTURE_PLUGIN_REGISTRY,
    list_operation_descriptors,
)


CAPABILITY_PARAMETERS = {
    "structure.adsorbate.variant_derivation": None,
    "structure.fragments.fixed_grid_slice": {
        "grid_parameters": {"cutoff_ry": 500, "relative_cutoff_ry": 60},
    },
    "structure.fragments.sub_hessian_mask": None,
    "structure.supported_cluster.adsorption": {
        "required_site_classes": ["top", "edge"],
    },
    "structure.input.user_supplied.ase": None,
    "structure.builder.cu13_icosahedron_cartesian_seed": {
        "geometry": "icosahedron",
        "element": "Cu",
        "coordinate_unit": "angstrom",
        "number_of_shells": 2,
        "center_shell_distance_angstrom": 2.5,
        "shell_nearest_neighbor_distance_angstrom": 2.5,
        "distance_tolerance_angstrom": 0.1,
        "vacuum_padding_per_side_angstrom": 15.0,
        "distance_evidence_refs": {
            "center_shell_distance": {"evidence_ref_ids": ["test-evidence"]},
            "shell_nearest_neighbor_distance": {"evidence_ref_ids": ["test-evidence"]},
        },
    },
}


def test_all_registered_pure_python_capabilities_declare_win32():
    registered = {
        row["capability_id"]: row
        for row in STRUCTURE_PLUGIN_REGISTRY.descriptors()
    }
    for capability_id in CAPABILITY_PARAMETERS:
        descriptor = registered[capability_id]
        assert "win32" in descriptor["platforms"]
        # Importers are format parsers, not geometry Builders. Keep their
        # independent applicability status unchanged; only check platform
        # declaration here. Other capabilities also pass normal resolution.
        if descriptor["applicability_status"] == "VERIFIED_FOR_SCOPE":
            parameters = CAPABILITY_PARAMETERS[capability_id]
            STRUCTURE_PLUGIN_REGISTRY.resolve_capability(
                capability_id, parameters=parameters, platform="win32",
            )


def test_pure_python_operation_policy_descriptors_declare_win32():
    descriptors = list_operation_descriptors()
    required_operations = {
        "dock_finite_cluster_on_support",
        "pre_relax_and_filter_candidates",
        "build_finite_metal_cluster",
    }
    selected = [row for row in descriptors if row.get("operation_id") in required_operations]
    assert required_operations.issubset({row.get("operation_id") for row in selected})
    assert all("win32" in row.get("platforms", []) for row in selected)

def test_every_registered_python_structure_capability_declares_win32():
    """Audit the complete Python capability catalogue, not a hand-picked subset."""
    descriptors = STRUCTURE_PLUGIN_REGISTRY.descriptors()
    python_descriptors = [
        row for row in descriptors
        if isinstance(row.get("entrypoint"), str) and ":" in row["entrypoint"]
        and any(
            token in " ".join(
                str(row.get(field) or "")
                for field in ("plugin_id", "capability_id", "entrypoint", "description")
            ).casefold()
            for token in ("ase", "rdkit", "stk", "mace")
        )
    ]
    assert python_descriptors, "expected registered ASE/RDKit/STK/MACE Python capabilities"
    missing = [
        row.get("capability_id") or row.get("plugin_id")
        for row in python_descriptors
        if "win32" not in row.get("platforms", [])
    ]
    assert not missing, f"Python structure capabilities missing win32 support: {missing}"


def test_every_current_structure_operation_policy_declares_win32():
    """Current operation policies are Python adapters and must be Windows-resolvable."""
    descriptors = [
        row for row in list_operation_descriptors()
        if row.get("schema_version") == "1.1.0"
    ]
    assert descriptors, "expected current versioned structure operation policies"
    missing = [
        f"{row.get('operation_id')}@{row.get('descriptor_version')}"
        for row in descriptors
        if "win32" not in row.get("platforms", [])
    ]
    assert not missing, f"current Python operation policies missing win32 support: {missing}"
