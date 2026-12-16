"""Regression tests for crystallographic slab and surface adsorption builders."""
from __future__ import annotations

import unittest

from pipeline_contracts.model_plugins.structure.crystal_slab import (
    adsorb_on_crystal_slab,
    build_crystal_slab,
)
from pipeline_contracts.model_plugins.structure.structure_plugin_registry import StructurePluginRegistry


class StructurePluginDiscoveryTests(unittest.TestCase):
    def test_crystal_slab_capabilities_are_discovered_and_validated(self):
        registry = StructurePluginRegistry()
        rows = registry.descriptors("BUILDER", include_model_neutral=True)
        ids = {row["plugin_id"] for row in rows}
        self.assertIn("pymatgen_crystal_slab_builder", ids)
        self.assertIn("pymatgen_slab_adsorbate_builder", ids)
        self.assertEqual(
            registry.resolve_capability("structure.periodic_slab.crystal_builder")["execution_status"],
            "AVAILABLE",
        )
        self.assertEqual(
            registry.resolve_capability("structure.periodic_slab.adsorption_builder")["execution_status"],
            "AVAILABLE",
        )
        self.assertTrue(registry.supports_operation("generate_slabs"))
        self.assertTrue(registry.supports_operation("build_adsorbate_candidates"))
        from pipeline_contracts.model_plugins.structure.operation_policy import load_operation_descriptor
        slab_operation = load_operation_descriptor("generate_slabs", "1.0.0")
        adsorbate_operation = load_operation_descriptor("build_adsorbate_candidates", "1.0.0")
        self.assertEqual(slab_operation["operation_name"], "build_crystal_slab")
        self.assertEqual(adsorbate_operation["operation_name"], "adsorb_on_crystal_slab")


try:
    import ase  # noqa: F401
    import pymatgen  # noqa: F401
    HAS_STRUCTURE_DEPS = True
except ImportError:
    HAS_STRUCTURE_DEPS = False


@unittest.skipUnless(HAS_STRUCTURE_DEPS, "ASE and pymatgen optional structure dependencies are required")
class CrystalSlabBuilderTests(unittest.TestCase):
    def _slab(self, symbol="Cu", miller=(1, 1, 1), layers=5):
        from ase.build import bulk

        lattice = 3.61 if symbol == "Cu" else 3.92
        crystal = bulk(symbol, "fcc", a=lattice, cubic=True)
        result = build_crystal_slab(
            crystal,
            {
                "miller_index": list(miller),
                "n_layers": layers,
                "vacuum_angstrom": 14.0,
                "primitive": False,
                "lll_reduce": False,
                "reorient_lattice": True,
                "symmetrically_distinct": True,
                "layer_tolerance_angstrom": 0.20,
                "supercell_repeat": [2, 2, 1],
                "fixed_bottom_layers": 2,
            },
        )
        self.assertEqual(result["status"], "SLABS_READY", result)
        return result["candidates"][0]

    def test_fcc_cu_111_exact_layers_repeat_and_fixed_bottom_mask(self):
        candidate = self._slab("Cu", (1, 1, 1), 5)
        structure = candidate["structure"]
        metadata = structure["metadata"]
        self.assertEqual(metadata["n_layers"], 5)
        self.assertEqual(metadata["supercell_repeat"], [2, 2, 1])
        self.assertEqual(metadata["fixed_bottom_layers"], 2)
        self.assertGreater(len(metadata["fixed_atom_indices"]), 0)
        self.assertEqual(len(set(metadata["fixed_atom_indices"])), len(metadata["fixed_atom_indices"]))
        self.assertTrue(any(item.get("name") == "FixAtoms" for item in structure["constraints"]))
        self.assertTrue(metadata["c_axis_orthogonal_to_surface"])
        self.assertTrue(metadata["centered_in_vacuum"])
        self.assertTrue(metadata["is_stoichiometric"])
        self.assertIn("is_symmetric", metadata)
        self.assertIn("is_polar", metadata)

    def test_pt_100_by_minimum_thickness_and_automatic_lateral_repeat(self):
        from ase.build import bulk

        platinum = bulk("Pt", "fcc", a=3.92, cubic=True)
        result = build_crystal_slab(
            platinum,
            {
                "miller_index": [1, 0, 0],
                "min_slab_size_angstrom": 7.0,
                "vacuum_angstrom": 12.0,
                "min_lateral_length_angstrom": 8.0,
                "fixed_bottom_layers": 1,
            },
        )
        self.assertEqual(result["status"], "SLABS_READY", result)
        metadata = result["candidates"][0]["metadata"]
        self.assertGreaterEqual(metadata["n_layers"], 2)
        self.assertGreaterEqual(metadata["supercell_repeat"][0], 1)
        self.assertGreaterEqual(metadata["supercell_repeat"][1], 1)
        self.assertIn("top_termination_elements", metadata)

    def test_binary_compound_termination_layer_and_polarity_metadata(self):
        from pymatgen.core import Lattice, Structure

        binary = Structure(
            Lattice.cubic(5.64),
            ["Na", "Cl"],
            [[0.0, 0.0, 0.0], [0.0, 0.5, 0.5]],
        )
        binary.add_oxidation_state_by_element({"Na": 1, "Cl": -1})
        result = build_crystal_slab(
            binary,
            {
                "miller_index": [1, 0, 0],
                "n_layers": 4,
                "vacuum_angstrom": 15.0,
                "primitive": False,
                "symmetrically_distinct": True,
                "layer_tolerance_angstrom": 0.20,
            },
        )
        self.assertIn(result["status"], {"SLABS_READY", "NO_CANDIDATES"}, result)
        if result["candidates"]:
            metadata = result["candidates"][0]["metadata"]
            self.assertEqual(metadata["n_layers"], 4)
            self.assertIsInstance(metadata["is_polar"], bool)
            self.assertIsInstance(metadata["is_symmetric"], bool)
            self.assertIsInstance(metadata["is_stoichiometric"], bool)
            self.assertIn("top", metadata["terminations"])
            self.assertIn("bottom", metadata["terminations"])

    def test_symmetric_and_nonpolar_filters(self):
        from ase.build import bulk

        result = build_crystal_slab(
            bulk("Cu", "fcc", a=3.61, cubic=True),
            {
                "miller_index": [1, 1, 1],
                "n_layers": 5,
                "vacuum_angstrom": 12.0,
                "require_symmetric": True,
                "reject_polar": True,
                "primitive": False,
            },
        )
        self.assertEqual(result["status"], "SLABS_READY", result)
        self.assertTrue(all(row["metadata"]["is_symmetric"] for row in result["candidates"]))
        self.assertTrue(all(not row["metadata"]["is_polar"] for row in result["candidates"]))

    def test_co_adsorption_anchor_periodic_collision_and_vacuum_repair(self):
        from ase import Atoms

        slab = self._slab("Cu", (1, 1, 1), 5)
        co = Atoms("CO", positions=[[0.0, 0.0, 0.0], [0.0, 0.0, 1.13]])
        result = adsorb_on_crystal_slab(
            slab["structure"],
            co,
            {
                "positions": ["ontop"],
                "anchor_index": 0,
                "orientation_vector": [0.0, 0.0, 1.0],
                "binding_height_angstrom": 1.85,
                "height_angstrom": 1.0,
                "distance_angstrom": 0.0,
                "min_remaining_vacuum_angstrom": 28.0,
                "collision_scale": 0.68,
                "max_height_adjustment_angstrom": 1.2,
                "max_candidates": 6,
            },
        )
        self.assertEqual(result["status"], "ADSORPTION_CANDIDATES_READY", result)
        structure = result["candidates"][0]["structure"]
        self.assertEqual(structure["atom_count"], slab["structure"]["atom_count"] + 2)
        metadata = structure["metadata"]
        self.assertEqual(metadata["anchor_index"], 0)
        self.assertGreaterEqual(metadata["remaining_vacuum_angstrom"], 28.0 - 1e-6)
        self.assertGreater(metadata["vacuum_added_angstrom"], 0.0)
        self.assertEqual(metadata["pbc_collision_check"], "ASE minimum-image + adjacent in-plane adsorbate images")
        from ase import Atoms
        from pipeline_contracts.model_plugins.structure.crystal_slab import _has_periodic_collision
        source_structure = slab["structure"]
        source_atoms = Atoms(
            symbols=source_structure["species"],
            positions=source_structure["positions_angstrom"],
            cell=source_structure["cell_angstrom"],
            pbc=source_structure["periodic_boundary_conditions"],
        )
        combined_species = structure["species"]
        combined_positions = structure["positions_angstrom"]
        self.assertFalse(
            _has_periodic_collision(
                source_atoms,
                combined_positions[-2:],
                combined_species[-2:],
                metadata["collision_scale_covalent_radii"],
            )
        )

    def test_h2o_multi_atom_anchor_adsorption(self):
        from ase import Atoms

        slab = self._slab("Pt", (1, 0, 0), 5)
        water = Atoms(
            "OH2",
            positions=[[0.0, 0.0, 0.0], [0.9572, 0.0, 0.0], [-0.239987, 0.927297, 0.0]],
        )
        result = adsorb_on_crystal_slab(
            slab["structure"],
            water,
            {
                "positions": ["ontop"],
                "anchor_index": 0,
                "orientation_vector": [0.0, 0.0, 1.0],
                "binding_height_angstrom": 2.0,
                "min_remaining_vacuum_angstrom": 12.0,
                "collision_scale": 0.65,
            },
        )
        self.assertEqual(result["status"], "ADSORPTION_CANDIDATES_READY", result)
        self.assertEqual(result["candidates"][0]["structure"]["atom_count"], slab["structure"]["atom_count"] + 3)

    def test_invalid_layer_controls_fail_closed(self):
        from ase.build import bulk

        result = build_crystal_slab(
            bulk("Cu", "fcc", a=3.61, cubic=True),
            {"miller_index": [1, 1, 1], "n_layers": 4, "min_slab_size_angstrom": 8.0},
        )
        self.assertEqual(result["status"], "NEEDS_DECISION")


if __name__ == "__main__":
    unittest.main()
