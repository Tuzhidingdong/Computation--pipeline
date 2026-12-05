from __future__ import annotations

import json

import numpy as np
import pytest
from ase import Atoms

from pipeline_contracts.model_plugins.structure import (
    STRUCTURE_PLUGIN_REGISTRY,
    adsorb_on_supported_cluster,
    classify_cluster_sites,
    derive_adsorbate_variant,
    export_sub_hessian_mask,
    slice_fragments_fixed_grid,
)


def _supported_cluster() -> Atoms:
    support_xy = [(x, y, 0.0) for x in (-4.0, 0.0, 4.0) for y in (-4.0, 0.0, 4.0)]
    cluster = [
        (0.0, 0.0, 1.8),   # interface layer
        (2.4, 0.0, 3.0),   # edge layer
        (-2.4, 0.0, 3.0),  # edge layer
        (0.0, 0.0, 4.8),   # exposed top layer
    ]
    atoms = Atoms(
        symbols=["C"] * (len(support_xy) + len(cluster)),
        positions=support_xy + cluster,
        cell=[16.0, 16.0, 16.0],
        pbc=False,
    )
    atoms.set_array(
        "role",
        np.asarray(["support"] * len(support_xy) + ["cluster"] * len(cluster), dtype="U16"),
    )
    atoms.set_array(
        "fragment_id",
        np.asarray(["support"] * len(support_xy) + ["cluster"] * len(cluster), dtype="U16"),
    )
    return atoms


def test_site_classification_uses_support_normal_height_and_cluster_coordination():
    records = classify_cluster_sites(_supported_cluster())
    classes = {row["site_class"] for row in records}
    assert {"interface", "top", "edge"}.issubset(classes)
    top = next(row for row in records if row["site_class"] == "top")
    interface = next(row for row in records if row["site_class"] == "interface")
    assert top["height_angstrom"] > interface["height_angstrom"]
    assert all(row["coordination_number"] >= 0 for row in records)


def test_adsorption_enforces_required_site_strata_and_marks_new_atoms_as_adsorbate():
    template = Atoms("CH", positions=[[0.0, 0.0, 0.0], [0.0, 0.0, 1.0]])
    result = adsorb_on_supported_cluster(
        _supported_cluster(),
        template,
        anchor_index=0,
        orientation_vector=[0.0, 0.0, 1.0],
        required_site_classes={"top": 1, "edge": 1},
        max_candidates=2,
        bond_length_angstrom=1.8,
    )
    assert len(result.candidates) == 2
    assert {row.site_class for row in result.candidates} == {"top", "edge"}
    for candidate in result.candidates:
        assert list(candidate.atoms.get_array("role")[-2:]) == ["adsorbate", "adsorbate"]
        assert candidate.atoms.get_array("adsorbate_mask")[-2:].tolist() == [True, True]
        assert candidate.atoms.positions.shape[0] == len(_supported_cluster()) + 2


def test_adsorption_rejects_unavailable_required_site_class_before_building():
    with pytest.raises(ValueError, match="required site class"):
        adsorb_on_supported_cluster(
            _supported_cluster(),
            {"symbols": ["H"], "positions_angstrom": [[0.0, 0.0, 0.0]], "anchor_index": 0},
            required_site_classes={"terrace": 1, "top": 1},
        )


def test_derivation_preserves_parent_geometry_and_updates_adsorbate_mask():
    parent = Atoms(
        "CCCC",
        positions=[
            [0.0, 0.0, -2.5],
            [-1.4, 0.0, 0.0],
            [0.0, 0.0, 0.0],
            [2.0, 0.0, 0.0],
        ],
        cell=[10.0, 10.0, 10.0],
        pbc=False,
    )
    parent.set_array("role", np.asarray(["support", "adsorbate", "adsorbate", "cluster"], dtype="U16"))
    parent.set_array("atom_label", np.asarray(["base", "neighbour", "target", "cluster"], dtype="U16"))
    original_positions = parent.positions.copy()
    result = derive_adsorbate_variant(
        parent,
        adsorbate_indices=[1, 2],
        target_atom="target",
        functional_group={
            "symbols": ["H"],
            "positions_angstrom": [[0.0, 0.0, 0.0]],
            "anchor_index": 0,
        },
        bond_length_angstrom=1.1,
        bond_angle_degrees=109.5,
        reference_atom_index=1,
    )
    np.testing.assert_array_equal(result.atoms.positions[:len(parent)], original_positions)
    assert result.adsorbate_indices == (1, 2, 4)
    assert result.adsorbate_mask == (False, True, True, False, True)
    assert result.atoms.get_array("role")[-1] == "adsorbate"


def test_fixed_grid_slice_preserves_zero_coordinate_offset_and_cp2k_grid_contract():
    atoms = Atoms(
        "CCHH",
        positions=[
            [0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0],
            [1.0, 0.0, 1.0],
        ],
        cell=[8.0, 9.0, 10.0],
        pbc=False,
    )
    atoms.set_array("role", np.asarray(["support", "cluster", "adsorbate", "adsorbate"], dtype="U16"))
    atoms.set_array("fragment_id", np.asarray(["substrate", "substrate", "guest", "guest"], dtype="U16"))
    grid = {"cutoff_ry": 420.0, "relative_cutoff_ry": 55.0}
    slices = slice_fragments_fixed_grid(atoms, grid_parameters=grid)
    assert set(slices) == {"substrate", "guest"}
    for fragment in slices.values():
        np.testing.assert_array_equal(
            fragment.atoms.positions,
            atoms.positions[list(fragment.source_indices)],
        )
        assert fragment.cp2k_input_contract["center_coordinates"] is False
        assert fragment.cp2k_input_contract["source_coordinate_linf_angstrom"] == 0.0
        np.testing.assert_array_equal(fragment.cp2k_input_contract["cell_angstrom"], atoms.cell.array)
        assert fragment.cp2k_input_contract["mgrid_parameters"] == grid
    assert len({item.cp2k_input_contract["grid_lock_sha256"] for item in slices.values()}) == 1


def test_fixed_grid_slice_supports_role_grouping_and_rejects_missing_grid_fields():
    atoms = _supported_cluster()
    slices = slice_fragments_fixed_grid(
        atoms,
        group_by="role",
        grid_parameters={"cutoff_ry": 400.0, "relative_cutoff_ry": 50.0},
        include_groups=["support", "cluster"],
    )
    assert set(slices) == {"support", "cluster"}
    with pytest.raises(ValueError, match="relative_cutoff"):
        slice_fragments_fixed_grid(atoms, group_by="role", grid_parameters={"cutoff_ry": 400.0})


def test_sub_hessian_mask_exports_variable_indices_and_true_means_frozen(tmp_path):
    atoms = _supported_cluster()
    roles = atoms.get_array("role").copy()
    roles[-2:] = "adsorbate"
    atoms.set_array("role", roles)
    destination = tmp_path / "sub_hessian_mask.json"
    payload = export_sub_hessian_mask(atoms, output_path=destination)
    assert payload["variable_atom_indices"] == [len(atoms) - 2, len(atoms) - 1]
    assert payload["frozen_atom_mask"][-2:] == [False, False]
    assert all(payload["frozen_atom_mask"][:-2])
    assert payload["ase_vibrations"]["indices"] == payload["variable_atom_indices"]
    assert payload["cp2k_energy_force"]["active_atom_indices"] == payload["variable_atom_indices"]
    assert json.loads(destination.read_text(encoding="utf-8")) == payload


def test_model_neutral_builders_are_registered_and_do_not_require_element_or_formula_scope():
    descriptors = STRUCTURE_PLUGIN_REGISTRY.descriptors(
        "BUILDER", include_model_neutral=True
    )
    capability_ids = {row["capability_id"] for row in descriptors}
    # Legacy enumeration intentionally retains model-scoped-only defaults.
    legacy_descriptors = STRUCTURE_PLUGIN_REGISTRY.descriptors("BUILDER")
    assert all(row["model_type_scope"] == "MODEL_SCOPED" for row in legacy_descriptors)
    assert {
        "structure.supported_cluster.adsorption",
        "structure.adsorbate.variant_derivation",
        "structure.fragments.fixed_grid_slice",
        "structure.fragments.sub_hessian_mask",
    }.issubset(capability_ids)

    row = STRUCTURE_PLUGIN_REGISTRY.resolve_capability(
        "structure.supported_cluster.adsorption",
        parameters={"required_site_classes": {"top": 1, "edge": 1}},
    )
    assert row["model_type_scope"] == "MODEL_NEUTRAL"
    assert row["supported_elements"] == []
    assert row["supported_compositions"] == []

    query = STRUCTURE_PLUGIN_REGISTRY.query_geometry_builders(
        "non_periodic_supported_cluster",
        parameters={"required_site_classes": {"top": 1}},
    )
    assert [item["capability_id"] for item in query["selected"]] == [
        "structure.supported_cluster.adsorption"
    ]
    # Legacy chemical-scope lookup intentionally remains isolated from neutral transforms.
    legacy_query = STRUCTURE_PLUGIN_REGISTRY.query_builders(
        "UNLISTED_MODEL_TYPE",
        elements=["C", "H"],
        composition={"C": 1, "H": 1},
        geometry="non_periodic_supported_cluster",
        parameters={"required_site_classes": {"top": 1}},
    )
    assert "structure.supported_cluster.adsorption" not in {
        item["capability_id"] for item in legacy_query["selected"]
    }
