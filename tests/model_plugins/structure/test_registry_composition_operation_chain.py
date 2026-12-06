from __future__ import annotations

import numpy as np
import pytest
from ase import Atoms

from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY
from pipeline_contracts.model_plugins.structure.core import ase_structure_mapping
from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY


def _invoke_structure_operation(operation_id, arguments, *, output_dir=None, capability_ref=None):
    registered = [
        row for row in STRUCTURE_PLUGIN_REGISTRY.descriptors("BUILDER", include_model_neutral=True)
        if str(row.get("entrypoint") or "").rsplit(":", 1)[-1] == operation_id
    ]
    if registered:
        if len(registered) != 1:
            raise LookupError(f"ambiguous Structure capability for {operation_id!r}")
        if capability_ref is None:
            capability_ref = {
                "capability_id": registered[0]["capability_id"],
                "capability_version": registered[0]["capability_version"],
                "operation_id": operation_id,
            }
        return STRUCTURE_PLUGIN_REGISTRY.invoke_operation(
            operation_id,
            arguments,
            output_dir=output_dir,
            platform="win32",
            capability_ref=capability_ref,
        )
    if capability_ref is not None:
        raise LookupError(
            f"explicit Structure capability reference has no registered owner for {operation_id!r}"
        )
    # Legacy RDKit conformer construction is still registered only with the
    # shared ModelPluginRegistry. New Structure capabilities never use this
    # compatibility path, and an explicit Structure pin can never fall back.
    return MODEL_PLUGIN_REGISTRY.invoke(operation_id, arguments, output_dir=output_dir)


def _support():
    return {
        "species": ["X", "X", "X"],
        "positions_angstrom": [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
        "arrays": {
            "atom_id": ["s0", "s1", "s2"],
            "fragment_id": ["support-fragment"] * 3,
            "source_tag": ["surface"] * 3,
        },
        "cell_angstrom": [[12.0, 0.0, 0.0], [0.0, 12.0, 0.0], [0.0, 0.0, 12.0]],
        "periodic_boundary_conditions": [False, False, False],
    }


def _cluster():
    return {
        "species": ["Y", "Y"],
        "positions_angstrom": [[0.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
        "arrays": {
            "atom_id": ["c0", "c1"],
            "fragment_id": ["cluster-fragment", "cluster-fragment"],
            "source_tag": ["cluster"] * 2,
        },
    }


def _topology():
    return {
        "scope": {"role": ["support", "cluster"]},
        "bonds": [
            {"atom1_id": "s0", "atom2_id": "s1", "distance_range_angstrom": [0.9, 1.1]},
            {"atom1_id": "s0", "atom2_id": "s2", "distance_range_angstrom": [0.9, 1.1]},
            {"atom1_id": "c0", "atom2_id": "c1", "distance_range_angstrom": [0.95, 1.05]},
        ],
        "new_bond_cutoffs_angstrom": {"X-Y": 0.75},
    }


class _MockCalculator:
    def get_potential_energy(self, structure=None):
        return -1.0


def _mock_relaxer(structure, *, calculator, fmax, max_steps):
    assert calculator is not None
    assert fmax == pytest.approx(0.05)
    assert max_steps == 40
    updated = dict(structure)
    updated["positions_angstrom"] = (
        np.asarray(updated["positions_angstrom"], dtype=float) + [0.01, 0.0, 0.0]
    ).tolist()
    return updated, {
        "energy_ev": -1.0,
        "max_force_ev_per_angstrom": 0.01,
        "converged": True,
        "optimizer": "test-mock-relaxer",
    }


def _supported_cluster() -> Atoms:
    support_xy = [(x, y, 0.0) for x in (-4.0, 0.0, 4.0) for y in (-4.0, 0.0, 4.0)]
    cluster = [
        (0.0, 0.0, 1.8),
        (2.4, 0.0, 3.0),
        (-2.4, 0.0, 3.0),
        (0.0, 0.0, 4.8),
    ]
    atoms = Atoms(
        symbols=["C"] * (len(support_xy) + len(cluster)),
        positions=support_xy + cluster,
        cell=[30.0, 30.0, 30.0],
        pbc=False,
    )
    atoms.set_array("role", np.asarray(["support"] * 9 + ["cluster"] * 4, dtype="U16"))
    atoms.set_array("fragment_id", np.asarray(["support"] * 9 + ["cu13_cluster"] * 4, dtype="U16"))
    atoms.set_array("atom_id", np.asarray([f"atom-{i}" for i in range(len(atoms))], dtype="U16"))
    return atoms


def test_registry_invokes_rigid_docking_then_mock_mace_relaxation():
    docked = _invoke_structure_operation(
        "dock_finite_cluster_on_support",
        {
            "support_structure": _support(),
            "cluster_structure": _cluster(),
            "n_candidates": 2,
            "distance_range_angstrom": [2.5, 4.5],
            "minimum_interfragment_distance_angstrom": 0.85,
            "random_seed": 20261205,
            "max_attempts_per_candidate": 1000,
        },
    )
    assert docked["candidate_count"] == 2
    assert docked["parameters"]["minimum_interfragment_distance_angstrom"] == pytest.approx(0.85)

    relaxed = _invoke_structure_operation(
        "pre_relax_and_filter_candidates",
        {
            "candidate_set": docked,
            "topology": _topology(),
            "calculator": _MockCalculator(),
            "relaxer": _mock_relaxer,
            "fmax": 0.05,
            "max_steps": 40,
            "optimizer_name": "BFGS",
            "maxstep_angstrom": 0.025,
            "min_interatomic_distance_angstrom": 0.5,
            "n_keep": 2,
            "selection_policy": "structural_diversity",
            "topology_failure_policy": "reject",
        },
    )
    assert relaxed["relaxation_performed"] is True
    assert relaxed["selected_candidate_count"] >= 1
    assert relaxed["parameters"]["optimizer_name"] == "BFGS"
    assert relaxed["parameters"]["maxstep_angstrom"] == pytest.approx(0.025)
    assert relaxed["parameters"]["min_interatomic_distance_angstrom"] == pytest.approx(0.5)
    assert all(item["topology_preserved"] for item in relaxed["selected_candidates"])
    assert all(item["max_force_ev_per_angstrom"] <= 0.05 for item in relaxed["selected_candidates"])


def test_registry_invokes_site_adsorption_derivation_fixed_grid_and_hessian_mask():
    parent = _supported_cluster()
    adsorbed = _invoke_structure_operation(
        "adsorb_on_supported_cluster",
        {
            "structure": ase_structure_mapping(parent),
            "adsorbate_template": {
                "symbols": ["C", "H"],
                "positions_angstrom": [[0.0, 0.0, 0.0], [0.0, 0.0, 1.0]],
                "anchor_index": 0,
                "orientation_vector": [0.0, 0.0, 1.0],
            },
            "required_site_classes": ["top", "edge"],
            "max_candidates": 2,
            "bond_length_angstrom": 1.8,
        },
    )
    assert len(adsorbed["candidates"]) == 2
    assert {item["site_class"] for item in adsorbed["candidates"]} == {"top", "edge"}

    structure = adsorbed["candidates"][0]["structure"]
    arrays = structure["arrays"]
    arrays["fragment_id"][-2:] = ["adsorbate", "adsorbate"]
    adsorbate_indices = [
        index for index, role in enumerate(arrays["role"]) if role == "adsorbate"
    ]
    derived = _invoke_structure_operation(
        "derive_adsorbate_variant",
        {
            "optimized_structure": structure,
            "adsorbate_indices": adsorbate_indices,
            "target_atom": adsorbate_indices[0],
            "functional_group": {
                "symbols": ["H"],
                "positions_angstrom": [[0.0, 0.0, 0.0]],
                "anchor_index": 0,
                "orientation_vector": [0.0, 0.0, 1.0],
            },
            "bond_length_angstrom": 1.09,
            "bond_angle_degrees": 120.0,
        },
    )
    assert derived["status"] == "DERIVED_VARIANT_READY"

    final_structure = derived["structure"]
    final_arrays = final_structure["arrays"]
    final_arrays["fragment_id"][-1] = "adsorbate"
    # The generic 30/34 Å cell selector requires an already-positioned
    # source geometry; preserve relative geometry while moving this fixture
    # into the non-periodic cell before invoking the slicer.
    final_structure["positions_angstrom"] = [
        [coordinate + 15.0 for coordinate in position]
        for position in final_structure["positions_angstrom"]
    ]
    fragments = _invoke_structure_operation(
        "slice_fragments_fixed_grid",
        {
            "structure": final_structure,
            "group_by": "fragment_id",
            "grid_parameters": {"cutoff_ry": 500.0, "relative_cutoff_ry": 60.0},
            "include_groups": ["support", "cu13_cluster", "adsorbate"],
            "cell_angstrom": [30.0, 30.0, 30.0],
        },
    )
    assert set(fragments["fragments"]) == {"support", "cu13_cluster", "adsorbate"}
    assert all(
        fragment["cp2k_input_contract"]["center_coordinates"] is False
        for fragment in fragments["fragments"].values()
    )
    assert len({
        fragment["cp2k_input_contract"]["grid_lock_sha256"]
        for fragment in fragments["fragments"].values()
    }) == 1
    assert all(
        fragment["cp2k_input_contract"]["cell_angstrom"] == [
            [30.0, 0.0, 0.0], [0.0, 30.0, 0.0], [0.0, 0.0, 30.0]
        ]
        for fragment in fragments["fragments"].values()
    )

    # The alternate declared cell can be selected without moving any atoms.
    fragments_34 = _invoke_structure_operation(
        "slice_fragments_fixed_grid",
        {
            "structure": final_structure,
            "group_by": "fragment_id",
            "grid_parameters": {"cutoff_ry": 500.0, "relative_cutoff_ry": 60.0},
            "include_groups": ["support", "cu13_cluster", "adsorbate"],
            "cell_angstrom": [34.0, 34.0, 34.0],
        },
    )
    for fragment_id, fragment in fragments_34["fragments"].items():
        assert fragment["cp2k_input_contract"]["cell_angstrom"] == [
            [34.0, 0.0, 0.0], [0.0, 34.0, 0.0], [0.0, 0.0, 34.0]
        ]
        expected_indices = fragment["source_indices"]
        assert fragment["structure"]["positions_angstrom"] == [
            final_structure["positions_angstrom"][index] for index in expected_indices
        ]

    mask = _invoke_structure_operation(
        "export_sub_hessian_mask",
        {"structure": final_structure, "adsorbate_role": "adsorbate"},
    )
    assert mask["status"] == "SUB_HESSIAN_MASK_EXPORTED"
    assert mask["variable_atom_indices"]



def test_v41_recipe_data_drives_registry_wp1_wp2_wp3_wp4_chain(tmp_path):
    """Load WP1-WP4 JSON and pass their parameters through the generic registry."""
    import json
    from collections import Counter
    from pathlib import Path
    from copy import deepcopy

    recipe_root = Path(__file__).resolve().parents[3] / "projects" / "corr_dft_v4_1" / "recipes"
    wp1 = json.loads((recipe_root / "wp1_coordination_and_docking.json").read_text(encoding="utf-8"))
    wp2 = json.loads((recipe_root / "wp2_fixed_grid_slicing.json").read_text(encoding="utf-8"))
    wp34 = json.loads((recipe_root / "wp3_wp4_adsorption_and_electronics.json").read_text(encoding="utf-8"))

    # Support fixture is deliberately geometry-only. The v4.1 Cu13 coordinates,
    # IDs, topology edges, forbidden Cu-Sn rule and all numerical thresholds are
    # read from the project recipe data above.
    xy = [(x, y, 15.0) for x in (11.0, 15.0, 19.0) for y in (11.0, 15.0, 19.0)]
    symbols = ["C"] * 8 + ["Sn"]
    support_positions = [point for point in xy if point != (15.0, 15.0, 15.0)] + [(15.0, 15.0, 15.0)]
    support = Atoms(symbols=symbols, positions=support_positions, cell=[30.0, 30.0, 30.0], pbc=False)
    support.new_array("atom_id", np.asarray([f"support:atom:{i:03d}" for i in range(len(support))], dtype="U32"))
    support.new_array("fragment_id", np.asarray(["support"] * len(support), dtype="U16"))
    support.new_array("role", np.asarray(["support"] * len(support), dtype="U16"))

    cluster_recipe = wp1["supported_cluster_docking"]["cluster"]
    cluster_construction = wp1["supported_cluster_docking"]["cluster_construction"]
    assert cluster_construction["operation_id"] == "build_finite_metal_cluster"
    assert "build_source_backed_cu13_icosahedron" not in json.dumps(cluster_construction)
    builder_parameters = dict(cluster_construction["parameters"])
    assert "geometry_candidate_set" not in builder_parameters
    assert "construction_parameters" not in builder_parameters

    # The generic Builder requires an exact Owner construction decision and a
    # frozen ModelRecipe with per-parameter provenance; supply both explicitly.
    from pipeline_contracts.scientific_planning.bundle import canonical_sha256

    params = dict(builder_parameters)
    decision = {
        "decision_id": "v41-owner-construction-mode", "subject": "model_recipe.construction_mode",
        "selected_value": "OWNER_APPROVED_BUILDER_GENERATION", "project_id": "v41-project",
        "project_run_id": "v41-run", "target_id": "v41-cluster", "owner_identity": "owner",
        "owner_authority": "PROJECT_OWNER", "requires_user_approval": False,
        "applicable_scope": "v41-cluster", "decision_sha256": "a" * 64,
        "approval_ref": {"object_type": "LifecycleOwnerDecisionRecord",
                         "object_id": "v41-owner-construction-mode", "schema_version": "1.0.0",
                         "sha256": "a" * 64},
    }
    ref = {"evidence_id": "v41-cluster-scale", "source_type": "owner_intake",
           "source_uri": "synthetic://v41/scale", "source_sha256": "b" * 64,
           "locator": {"kind": "record", "value": "wp1.cluster"}}
    recipe = {
        "model_type": "FINITE_CLUSTER", "project_id": "v41-project",
        "project_run_id": "v41-run", "target_id": "v41-cluster",
        "composition": params.get("expected_composition"),
        "construction_parameters": params, "decision_records": [decision],
        "source_evidence_refs": [ref],
    }
    sources = [{
        "parameter_path": name, "source_kind": "MANIFEST_EVIDENCE",
        "evidence_ids": [ref["evidence_id"]], "value_sha256": canonical_sha256(value),
    } for name, value in params.items()]
    invocation = {
        **params,
        "project_id": "v41-project", "project_run_id": "v41-run", "target_id": "v41-cluster",
        "owner_construction_decision": decision,
        "model_recipe": recipe, "model_recipe_sha256": canonical_sha256(recipe),
        "construction_parameters": params,
        "construction_parameters_sha256": canonical_sha256(params),
        "construction_parameter_sources": sources,
        "construction_parameter_sources_sha256": canonical_sha256(sources),
    }
    cluster_build = MODEL_PLUGIN_REGISTRY.invoke(
        "build_finite_metal_cluster",
        invocation,
        output_dir=tmp_path / "generic-finite-cluster-builder",
    )
    assert cluster_build["status"] == "STRUCTURE_BUILT_FOR_REVIEW", cluster_build.get("errors")
    assert cluster_build["validation"]["status"] == "PASS"
    assert cluster_build["validation"]["readback"] == "PASS"
    assert cluster_build["provenance"]["builder_api"] == "ase.cluster.Icosahedron"
    cluster_mapping = deepcopy(cluster_build["structure"])
    cluster_mapping["arrays"] = dict(cluster_mapping.get("arrays") or {})
    assert len(cluster_mapping["species"]) == 13
    # A generic ASE constructor owns its own atom ordering. Do not paste the
    # source recipe's atom IDs onto a potentially different Builder ordering.
    # The test assigns deterministic Builder-local IDs; source-graph lineage is
    # validated separately by the ModelRecipe Builder handoff.
    atom_ids = [f"builder-cluster:atom:{index:06d}" for index in range(len(cluster_mapping["species"]))]
    cluster_fragment_id = str(cluster_construction["output_arrays"]["fragment_id"])
    cluster_mapping["arrays"].update({
        "atom_id": atom_ids,
        "role": ["cluster"] * len(atom_ids),
        "fragment_id": [cluster_fragment_id] * len(atom_ids),
    })
    dock_parameters = dict(wp1["supported_cluster_docking"]["operation_chain"][0]["parameters"])
    assert dock_parameters["minimum_interfragment_distance_angstrom"] == pytest.approx(0.8)
    docked = _invoke_structure_operation(
        "dock_finite_cluster_on_support",
        {
            "support_structure": support,
            "cluster_structure": cluster_mapping,
            **dock_parameters,
        },
    )
    assert docked["candidate_count"] == dock_parameters["n_candidates"] == 4
    assert docked["parameters"]["minimum_interfragment_distance_angstrom"] == pytest.approx(
        dock_parameters["minimum_interfragment_distance_angstrom"]
    )
    assert docked["parameters"]["forbidden_pair_min_distance"][0]["min_angstrom"] == 2.8

    atom_ids = cluster_mapping["arrays"]["atom_id"]
    cluster_positions = np.asarray(cluster_mapping["positions_angstrom"], dtype=float)
    pair_distances = [
        (i, j, float(np.linalg.norm(cluster_positions[i] - cluster_positions[j])))
        for i in range(len(atom_ids))
        for j in range(i + 1, len(atom_ids))
    ]
    recipe_bond_count = (
        len(cluster_recipe["center_shell_bonds"]) + len(cluster_recipe["bonds"])
    )
    ranked_distances = sorted(distance for _, _, distance in pair_distances)
    if (
        recipe_bond_count <= 0
        or len(ranked_distances) <= recipe_bond_count
        or not ranked_distances
        or ranked_distances[0] <= 0.0
    ):
        raise AssertionError("generic Builder output cannot resolve the declared nearest-neighbour shell")
    last_neighbour = ranked_distances[recipe_bond_count - 1]
    first_non_neighbour = ranked_distances[recipe_bond_count]
    shell_gap_ratio = first_non_neighbour / last_neighbour
    if shell_gap_ratio < 1.10:
        raise AssertionError(
            "generic Builder geometry does not separate its declared first-neighbour "
            f"shell from the next distance shell (gap ratio={shell_gap_ratio:.6f})"
        )
    # Use the recipe's declared topology count to locate the first-shell
    # boundary in the generated geometry, then verify a non-trivial gap to
    # the next shell. No element-specific lattice distance or source ordering
    # is assumed.
    bond_cutoff = (last_neighbour + first_non_neighbour) / 2.0
    bond_range = [ranked_distances[0] * 0.95, bond_cutoff]
    generated_bonds = [
        (i, j)
        for i, j, distance in pair_distances
        if bond_range[0] <= distance <= bond_range[1]
    ]
    assert len(generated_bonds) == recipe_bond_count, (
        "generic Builder geometry must reproduce the recipe's declared "
        "nearest-neighbour edge count without assuming source atom ordering"
    )
    topology = {
        "scope": {"role": ["support", "cluster"]},
        "bonds": [
            {
                "atom1_id": atom_ids[i],
                "atom2_id": atom_ids[j],
                "distance_range_angstrom": bond_range,
            }
            for i, j in generated_bonds
        ],
        # Rigid docking is non-covalent. The explicit pair-separation policy is
        # applied above; this guard rejects only atom overlap/new contacts.
        "new_bond_cutoffs_angstrom": {
            "default": 0.30,
        },
    }

    def recipe_mock_relaxer(structure, *, calculator, fmax, max_steps):
        assert calculator is not None
        assert fmax == pytest.approx(0.05)
        assert max_steps == wp1["supported_cluster_docking"]["operation_chain"][1]["parameters"]["max_steps"]
        updated = deepcopy(structure)
        updated["positions_angstrom"] = (
            np.asarray(updated["positions_angstrom"], dtype=float) + [0.001, 0.0, 0.0]
        ).tolist()
        return updated, {
            "energy_ev": -1.0,
            "max_force_ev_per_angstrom": 0.01,
            "converged": True,
            "optimizer": "v4.1-recipe-mock-relaxer",
        }

    relax_parameters = dict(wp1["supported_cluster_docking"]["operation_chain"][1]["parameters"])
    relaxed = _invoke_structure_operation(
        "pre_relax_and_filter_candidates",
        {
            "candidate_set": docked,
            "topology": topology,
            "calculator": object(),
            "relaxer": recipe_mock_relaxer,
            "fmax": relax_parameters["fmax"],
            "max_steps": relax_parameters["max_steps"],
            "optimizer_name": relax_parameters["optimizer_name"],
            "maxstep_angstrom": relax_parameters["maxstep_angstrom"],
            "min_interatomic_distance_angstrom": relax_parameters["min_interatomic_distance_angstrom"],
            "n_keep": relax_parameters["n_keep"],
            "minimum_selected_candidates": relax_parameters["minimum_selected_candidates"],
            "selection_policy": relax_parameters["selection_policy"],
            "rmsd_threshold_angstrom": relax_parameters["rmsd_threshold_angstrom"],
            "topology_failure_policy": relax_parameters["topology_failure_policy"],
        },
    )
    assert relaxed["relaxation_performed"] is True
    assert relaxed["parameters"]["optimizer_name"] == "BFGS"
    assert relaxed["parameters"]["maxstep_angstrom"] == 0.05
    assert relaxed["parameters"]["min_interatomic_distance_angstrom"] == 0.75
    assert relaxed["selected_candidate_count"] >= 3
    assert all(row["topology_preserved"] for row in relaxed["selected_candidates"])

    adsorption_template = wp34["adsorbate_template"]
    adsorption_parameters = dict(wp34["adsorption"]["parameters"])
    # The random rigid-docking stage above intentionally samples arbitrary
    # approach directions; it does not promise that one of its small set of
    # candidates exposes the recipe's required adsorption site classes.
    # For this downstream operation contract, build a deterministic, collision-
    # free review pose from the same ASE Builder output and the recipe-declared
    # center-separation interval. Docking and pre-relaxation remain independently
    # exercised above, while adsorption is tested against its actual geometry
    # gates rather than a lucky random orientation.
    from pipeline_contracts.model_plugins.structure.core import atoms_from_mapping
    from pipeline_contracts.model_plugins.structure.supported_cluster import classify_cluster_sites

    classifier_parameters = {
        key: adsorption_parameters[key]
        for key in (
            "coordination_cutoff_angstrom",
            "interface_height_angstrom",
            "interface_contact_angstrom",
            "top_height_tolerance_angstrom",
            "edge_max_coordination",
        )
        if key in adsorption_parameters
    }
    assert last_neighbour < classifier_parameters["coordination_cutoff_angstrom"] < first_non_neighbour, (
        "project coordination cutoff must include the complete Builder first-neighbour shell "
        "but exclude the next shell: "
        f"cutoff={classifier_parameters['coordination_cutoff_angstrom']:.6f}, "
        f"first_shell_max={last_neighbour:.6f}, next_shell_min={first_non_neighbour:.6f}"
    )
    builder_positions = np.asarray(cluster_mapping["positions_angstrom"], dtype=float)
    builder_center = builder_positions.mean(axis=0)
    support_positions = np.asarray(support.get_positions(), dtype=float)
    support_center = support_positions.mean(axis=0)
    distance_bounds = dock_parameters["distance_range_angstrom"]
    fixture_center_separation = (float(distance_bounds[0]) + float(distance_bounds[1])) / 2.0
    fixture_cluster_positions = (
        builder_positions - builder_center
        + support_center
        + np.asarray([0.0, 0.0, fixture_center_separation])
    )
    adsorption_mapping = deepcopy(relaxed["selected_candidates"][0]["structure"])
    adsorption_mapping["positions_angstrom"] = np.vstack(
        [support_positions, fixture_cluster_positions]
    ).tolist()
    adsorption_atoms = atoms_from_mapping(adsorption_mapping)
    site_records = classify_cluster_sites(adsorption_atoms, **classifier_parameters)
    site_classes = {record["site_class"] for record in site_records}
    required_site_classes = set(adsorption_parameters["required_site_classes"])
    assert required_site_classes.issubset(site_classes), (
        f"required={sorted(required_site_classes)}, "
        f"classes={dict(Counter(record['site_class'] for record in site_records))}, "
        f"coordination_histogram={dict(Counter(record['coordination_number'] for record in site_records))}"
    )
    minimum_support_separation = float(np.min(
        np.linalg.norm(
            fixture_cluster_positions[:, None, :] - support_positions[None, :, :],
            axis=2,
        )
    ))
    assert minimum_support_separation > classifier_parameters["interface_contact_angstrom"]
    adsorption_parameters["required_site_classes"] = sorted(required_site_classes)
    adsorbed = _invoke_structure_operation(
        "adsorb_on_supported_cluster",
        {
            "structure": adsorption_mapping,
            "adsorbate_template": adsorption_template,
            **adsorption_parameters,
        },
    )
    assert {row["site_class"] for row in adsorbed["candidates"]}.issuperset(required_site_classes)

    # Restore the recipe's stable HCCO atom identities on the four appended
    # template atoms so the two end-selective derivations use exact atom labels.
    parent_structure = adsorbed["candidates"][0]["structure"]
    arrays = parent_structure["arrays"]
    hcco_ids = list(adsorption_template["atom_ids"])
    total = len(parent_structure["species"])
    atom_labels = [f"source-atom-{i:06d}" for i in range(total - len(hcco_ids))] + hcco_ids
    arrays["atom_label"] = atom_labels
    adsorbate_indices = [
        i for i, role in enumerate(arrays["role"]) if role == "adsorbate"
    ]

    derived_results = {}
    for derivation in wp34["derivations"]:
        parameters = dict(derivation["parameters"])
        derived = _invoke_structure_operation(
            "derive_adsorbate_variant",
            {
                "optimized_structure": parent_structure,
                "adsorbate_indices": adsorbate_indices,
                "target_atom": derivation["target_atom"],
                "functional_group": derivation["functional_group"],
                **parameters,
            },
        )
        assert derived["status"] == "DERIVED_VARIANT_READY"
        derived_results[derivation["variant_id"]] = derived
    assert set(derived_results) == {
        "H2CCO_C_terminal_hydrogenation",
        "HCCOH_O_terminal_hydrogenation",
    }

    # Slice the HCCOH branch into the three fragments on the chosen WP2 cell.
    hccoh = derived_results["HCCOH_O_terminal_hydrogenation"]["structure"]
    slice_parameters = dict(wp2["slicing"]["operations"][0]["parameters"])
    sliced = _invoke_structure_operation(
        "slice_fragments_fixed_grid",
        {
            "structure": hccoh,
            "group_by": wp2["slicing"]["group_by"],
            "grid_parameters": wp2["slicing"]["mgrid_parameters"],
            "include_groups": wp2["slicing"]["required_fragment_ids"],
            "cell_angstrom": slice_parameters["cell_angstrom"],
        },
    )
    assert set(sliced["fragments"]) == set(wp2["slicing"]["required_fragment_ids"])
    assert len({
        row["cp2k_input_contract"]["grid_lock_sha256"]
        for row in sliced["fragments"].values()
    }) == 1
    assert all(
        row["cp2k_input_contract"]["center_coordinates"] is False
        for row in sliced["fragments"].values()
    )

    mask = _invoke_structure_operation(
        "export_sub_hessian_mask",
        {
            "structure": hccoh,
            "adsorbate_role": wp2["slicing"]["operations"][1]["parameters"]["adsorbate_role"],
        },
    )
    assert mask["status"] == "SUB_HESSIAN_MASK_EXPORTED"
    assert mask["variable_atom_indices"]

    # Gas-phase products are built from the WP3/WP4 SMILES via the public
    # RDKit+ASE operation, not reconstructed from formulas in the test.
    for gas in wp34["gas_phase_systems"]:
        output_dir = tmp_path / "gas" / gas["system_id"]
        built = _invoke_structure_operation(
            "build_molecule_conformer_from_smiles",
            {
                "smiles": gas["smiles"],
                "random_seed": gas["random_seed"],
                "optimize": False,
                "output_name": f"{gas['system_id']}.extxyz",
            },
            output_dir=output_dir,
        )
        assert built["status"] == "STRUCTURE_BUILT_FOR_REVIEW", built.get("errors")
        assert (output_dir / f"{gas['system_id']}.extxyz").is_file()
        observed = Counter(built["structure"]["species"])
        expected = {"H2": {"H": 2}, "H2CCO": {"C": 2, "H": 2, "O": 1}}[gas["system_id"]]
        assert dict(observed) == expected



def test_model_recipe_operation_runner_uses_structure_capability_registry(tmp_path):
    """The production DAG operation runner resolves capability pins before provider dispatch."""
    import json
    from pathlib import Path
    from pipeline_contracts.scientific_planning.model_recipe_dag_dispatch import (
        _registry_operation_runner,
    )

    parent = _supported_cluster()
    structure = ase_structure_mapping(parent)
    recipe = {
        "recipe_id": "SYNTHETIC_TEST-structure-capability-dispatch",
        "project_run_id": "SYNTHETIC_TEST-run",
        "data_classification": "SYNTHETIC_TEST_ONLY",
    }
    step = {
        "step_id": "export-mask",
        "operation_id": "export_sub_hessian_mask",
        "capability_ref": {
            "capability_id": "structure.fragments.sub_hessian_mask",
            "capability_version": "1.0.0",
            "operation_id": "export_sub_hessian_mask",
        },
        "input_bindings": [],
        "parameters": {
            "structure": structure,
            "adsorbate_role": "cluster",
        },
        "output_bindings": [{
            "output_name": "mask",
            "data_type": "sub_hessian_mask",
            "format_id": "application/vnd.pipeline.sub-hessian-mask+json",
            "schema_version": "1.0.0",
            "validator_operation_id": "validate_structure_operation_output",
            "validator_status": "VERIFIED",
            "output_adapter_id": "json_operation_result.v1",
        }],
    }
    runner = _registry_operation_runner(
        MODEL_PLUGIN_REGISTRY,
        recipe,
        structure_plugin_registry=STRUCTURE_PLUGIN_REGISTRY,
    )
    result = runner(step, {}, tmp_path)
    assert result["status"] == "SUCCEEDED"
    record = result["outputs"]["mask"]
    payload = json.loads(Path(record["path"]).read_text(encoding="utf-8"))
    assert payload["operation_id"] == "export_sub_hessian_mask"
    assert payload["payload"]["status"] == "SUB_HESSIAN_MASK_EXPORTED"
    assert payload["scientific_approval"] is False


def test_structure_capability_registry_rejects_wrong_capability_pin():
    from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY

    assert STRUCTURE_PLUGIN_REGISTRY.supports_operation("export_sub_hessian_mask")
    with pytest.raises(LookupError):
        STRUCTURE_PLUGIN_REGISTRY.invoke_operation(
            "export_sub_hessian_mask",
            {"structure": ase_structure_mapping(_supported_cluster()), "adsorbate_role": "cluster"},
            platform="win32",
            capability_ref={
                "capability_id": "structure.fragments.not_the_mask",
                "capability_version": "1.0.0",
            },
        )

def test_model_recipe_runner_never_falls_back_after_a_structure_pin_mismatch(tmp_path):
    from pipeline_contracts.scientific_planning.model_recipe_dag_dispatch import (
        _registry_operation_runner,
    )

    class FallbackRegistry:
        called = False

        def invoke(self, *args, **kwargs):
            self.called = True
            raise AssertionError("must not fall back after Structure capability identity mismatch")

    fallback = FallbackRegistry()
    runner = _registry_operation_runner(
        fallback,
        {"recipe_id": "SYNTHETIC_TEST", "project_run_id": "SYNTHETIC_TEST-run"},
        structure_plugin_registry=STRUCTURE_PLUGIN_REGISTRY,
    )
    step = {
        "step_id": "mask",
        "operation_id": "export_sub_hessian_mask",
        "capability_ref": {
            "capability_id": "structure.fragments.not_the_mask",
            "capability_version": "1.0.0",
            "operation_id": "export_sub_hessian_mask",
            "operation_version": "1.0.0",
            "provider_id": "wrong-provider",
        },
        "input_bindings": [],
        "parameters": {
            "structure": ase_structure_mapping(_supported_cluster()),
            "adsorbate_role": "cluster",
        },
    }
    with pytest.raises(LookupError):
        runner(step, {}, tmp_path)
    assert fallback.called is False

def test_mace_mp_0_recipe_configuration_reaches_optional_calculator_factory(monkeypatch):
    """Verify the recipe maps to MACE-MP-0 factory arguments without loading weights."""
    import json
    import sys
    from pathlib import Path
    from types import ModuleType

    from pipeline_contracts.model_plugins.structure.controlled_docking import (
        _make_mace_calculator,
    )

    recipe_root = Path(__file__).resolve().parents[3] / "projects" / "corr_dft_v4_1" / "recipes"
    wp1 = json.loads((recipe_root / "wp1_coordination_and_docking.json").read_text(encoding="utf-8"))
    relax_parameters = wp1["supported_cluster_docking"]["operation_chain"][1]["parameters"]

    calls = {}
    calculator = object()
    mace_package = ModuleType("mace")
    mace_package.__path__ = []
    calculators_module = ModuleType("mace.calculators")

    def fake_mace_mp(**kwargs):
        calls.update(kwargs)
        return calculator

    calculators_module.mace_mp = fake_mace_mp
    monkeypatch.setitem(sys.modules, "mace", mace_package)
    monkeypatch.setitem(sys.modules, "mace.calculators", calculators_module)

    observed = _make_mace_calculator(
        relax_parameters["calculator_name"],
        relax_parameters["calculator_options"],
    )

    assert observed is calculator
    assert calls == {
        **relax_parameters["calculator_options"],
        "default_dtype": "float32",
    }



def test_pre_relax_enforces_minimum_selected_candidate_count():
    from pipeline_contracts.model_plugins.structure.controlled_docking import ControlledDockingError

    atoms = Atoms(
        symbols=["C", "C", "C", "C"],
        positions=[
            [0.0, 0.0, 0.0],
            [2.0, 0.0, 0.0],
            [0.0, 0.0, 3.0],
            [2.0, 0.0, 3.0],
        ],
        cell=[12.0, 12.0, 12.0],
        pbc=False,
    )
    atoms.set_array("atom_id", np.asarray(["s0", "s1", "c0", "c1"], dtype="U8"))
    atoms.set_array("fragment_id", np.asarray(["support", "support", "cluster", "cluster"], dtype="U16"))
    atoms.set_array("role", np.asarray(["support", "support", "cluster", "cluster"], dtype="U16"))
    one_candidate = {
        "schema_version": "1.0.0",
        "candidates": [{
            "candidate_id": "only-candidate",
            "structure": ase_structure_mapping(atoms),
        }],
    }
    with pytest.raises(ControlledDockingError, match="below minimum_selected_candidates"):
        _invoke_structure_operation(
            "pre_relax_and_filter_candidates",
            {
                "candidate_set": one_candidate,
                "topology": {
                    "scope": {"role": ["support", "cluster"]},
                    "bonds": [],
                    "new_bond_cutoffs_angstrom": {"default": 0.5},
                },
                "fmax": 0.05,
                "n_keep": 4,
                "minimum_selected_candidates": 3,
                "selection_policy": "structural_diversity",
            },
        )
