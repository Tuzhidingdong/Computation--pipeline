from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest

import numpy as np
from ase import Atoms
from ase.io import read, write

from pipeline_contracts.scientific_planning.structure_generation_adapter import execute_model_recipe


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _source(path: Path, atoms: Atoms, artifact_id: str) -> dict:
    write(str(path), atoms, format="extxyz")
    digest = _sha(path)
    return {"path": str(path), "sha256": digest, "artifact_id": artifact_id, "artifact_sha256": digest}


def _endpoint_context() -> dict:
    values = {
        "charge": 0, "spin_multiplicity": 1, "constraints": [],
        "method_fingerprint": {"engine": "synthetic-no-calculator", "xc": "PBE", "basis": "TEST_ONLY", "fingerprint_version": 1},
    }
    return {"initial": dict(values), "final": dict(values)}


class StructureGenerationAdapterTests(unittest.TestCase):
    def test_real_registered_ase_idpp_builder_creates_file_and_readback_receipt(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            initial = Atoms("OH2", positions=[[0, 0, 0], [0.9572, 0, 0], [-0.239987, 0.927297, 0]], cell=[12, 12, 12], pbc=False)
            angle = np.deg2rad(38)
            rotation = np.array([[np.cos(angle), -np.sin(angle), 0], [np.sin(angle), np.cos(angle), 0], [0, 0, 1]])
            final = initial.copy()
            final.positions = initial.positions @ rotation.T + np.array([0.15, 0, 0])
            first = _source(root / "initial.extxyz", initial, "SYNTHETIC-INITIAL")
            last = _source(root / "final.extxyz", final, "SYNTHETIC-FINAL")
            recipe = {
                "schema_version": "model-recipe/v1", "recipe_id": "synthetic-water-idpp",
                "model_type": "transition-state initial path", "data_classification": "SYNTHETIC",
                "required_capabilities": ["transition-state initial path"],
                "construction_steps": [{
                    "step_id": "idpp-path", "capability": "transition-state initial path", "builder_id": "ase_neb_idpp",
                    "parameters": {
                        "initial_structure": first, "final_structure": last,
                        "recipe": {
                            "atom_mapping_initial_to_final": [0, 1, 2], "number_of_images": 5,
                            "endpoint_context": _endpoint_context(),
                            "idpp": {"steps": 60, "fmax_angstrom_per_step": 0.05, "mic": False},
                            "validation": {"minimum_pair_distance_angstrom": 0.55},
                        },
                    },
                }],
            }
            result = execute_model_recipe(recipe, output_dir=root / "candidates")
            self.assertEqual(result["status"], "STRUCTURES_BUILT", result["diagnostics"])
            self.assertEqual(len(result["candidate_structures"]), 1)
            candidate = result["candidate_structures"][0]
            path = Path(candidate["path"])
            self.assertEqual(_sha(path), candidate["sha256"])
            self.assertEqual(candidate["format_id"], "extxyz")
            self.assertEqual(candidate["atom_count"], 3)
            self.assertEqual(candidate["composition"], {"H": 2, "O": 1})
            self.assertEqual(len(candidate["atom_ids"]), 3)
            self.assertEqual(len(set(candidate["atom_ids"])), 3)
            self.assertEqual(candidate["validation"]["status"], "PASS")
            self.assertEqual(candidate["validation"]["readback"], "PASS")
            self.assertEqual(candidate["data_classification"], "SYNTHETIC")
            self.assertEqual({x["artifact_id"] for x in candidate["source_artifacts"]}, {"SYNTHETIC-INITIAL", "SYNTHETIC-FINAL"})
            frames = read(str(path), index=":")
            self.assertEqual(len(frames), 5)
            for frame in frames:
                self.assertEqual(frame.get_chemical_symbols(), ["O", "H", "H"])
                self.assertEqual(frame.arrays["atom_id"].tolist(), candidate["atom_ids"])
                self.assertTrue(np.isfinite(frame.positions).all())
                self.assertEqual(frame.pbc.tolist(), [False, False, False])
            execution = result["provenance"]["builder_executions"][0]
            self.assertEqual(execution["operation"], "build_neb_initial_path")
            self.assertIn("ase_version=", execution["builder_version"])
            receipt = Path(result["provenance"]["receipt_path"])
            self.assertEqual(_sha(receipt), result["provenance"]["receipt_sha256"])

    def test_existing_v41_ase_builder_runs_only_from_explicit_finite_cluster_recipe(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            model_spec = {
                "schema_version": "1.0.0", "project_id": "SYNTHETIC-PROJECT", "model_id": "synthetic-water",
                "atoms": [
                    {"atom_id": "O-1", "element": "O", "position": [0, 0, 0]},
                    {"atom_id": "H-1", "element": "H", "position": [0.9572, 0, 0]},
                    {"atom_id": "H-2", "element": "H", "position": [-0.239987, 0.927297, 0]},
                ],
                "bonds": [
                    {"atom1": "O-1", "atom2": "H-1", "kind": "covalent", "order": 1, "distance_range_angstrom": [0.9, 1.1]},
                    {"atom1": "O-1", "atom2": "H-2", "kind": "covalent", "order": 1, "distance_range_angstrom": [0.9, 1.1]},
                ],
                "fragments": {"water": {"atom_ids": ["O-1", "H-1", "H-2"]}},
                "expected": {"atom_count": 3, "charge": 0, "multiplicity": 1, "candidate_count": 1, "formula": "H2O", "composition": {"O": 1, "H": 2}},
                "build_constraints": {
                    "candidate_transforms": [{
                        "candidate_id": "identity", "fragment_id": "water", "origin": [0, 0, 0],
                        "axis": [0, 0, 1], "angle_degrees": 0, "translation": [0, 0, 0],
                    }],
                    "random_seed": None, "donor_atoms": [],
                },
                "evidence": [{"classification": "SYNTHETIC", "source": "test fixture"}],
            }
            recipe = {
                "schema_version": "model-recipe/v1", "recipe_id": "synthetic-finite-cluster",
                "model_type": "finite_cluster", "data_classification": "SYNTHETIC",
                "required_capabilities": ["finite_cluster.explicit_atom_graph"],
                "construction_steps": [{
                    "step_id": "explicit-graph", "capability": "finite_cluster.explicit_atom_graph",
                    "builder_id": "ase_v41_explicit_atom_graph",
                    "parameters": {"model_spec": model_spec, "pseudopotential_valence": {"O": 6, "H": 1}},
                }],
            }
            result = execute_model_recipe(recipe, output_dir=root / "built")
            self.assertEqual(result["status"], "STRUCTURES_BUILT", result["diagnostics"])
            candidate = result["candidate_structures"][0]
            self.assertEqual(candidate["builder_id"], "v41_ase_explicit_atom_graph")
            self.assertEqual(candidate["validation"]["status"], "PASS")
            self.assertEqual(candidate["composition"], {"H": 2, "O": 1})
            self.assertEqual(candidate["atom_ids"], ["O-1", "H-1", "H-2"])
            self.assertEqual(_sha(Path(candidate["path"])), candidate["sha256"])
            self.assertTrue(Path(candidate["validation"]["topology_path"]).is_file())

    def test_slab_builder_is_not_misrouted_to_finite_cluster(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "must-not-exist"
            recipe = {
                "model_type": "finite_cluster", "required_capabilities": ["slab/surface"],
                "construction_steps": [{
                    "step_id": "slab", "operation": "generate_slabs", "capability": "slab/surface",
                    "parameters": {"source": {}, "recipe": {}},
                }],
            }
            result = execute_model_recipe(recipe, output_dir=out)
            self.assertEqual(result["status"], "TOOL_UNAVAILABLE")
            self.assertFalse(out.exists())
            self.assertEqual(result["diagnostics"][0]["code"], "STRUCTURE_ROUTE_MISMATCH")

    def test_unknown_builder_fails_closed_without_output(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "must-not-exist"
            recipe = {
                "required_capabilities": ["finite_cluster.explicit_atom_graph"],
                "construction_steps": [{"step_id": "unknown", "builder_id": "invented-geometry-engine",
                                        "capability": "finite_cluster.explicit_atom_graph", "parameters": {}}],
            }
            result = execute_model_recipe(recipe, output_dir=out)
            self.assertEqual(result["status"], "TOOL_UNAVAILABLE")
            self.assertFalse(out.exists())

    def test_decision_required_recipe_does_not_generate_geometry(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "must-not-exist"
            recipe = {
                "status": "DECISION_REQUIRED", "required_capabilities": ["molecule/conformer"],
                "construction_steps": [{
                    "step_id": "conformer", "operation": "build_molecule_conformer_from_smiles",
                    "capability": "molecule/conformer", "parameters": {"smiles": "O", "random_seed": 1},
                }],
            }
            result = execute_model_recipe(recipe, output_dir=out)
            self.assertEqual(result["status"], "IMPLEMENTATION_GAP")
            self.assertFalse(out.exists())

    def test_missing_builder_inputs_do_not_create_output(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "must-not-exist"
            recipe = {
                "required_capabilities": ["transition-state initial path"],
                "construction_steps": [{
                    "step_id": "incomplete", "operation": "build_neb_initial_path",
                    "capability": "transition-state initial path", "parameters": {"initial_structure": {}},
                }],
            }
            result = execute_model_recipe(recipe, output_dir=out)
            self.assertEqual(result["status"], "IMPLEMENTATION_GAP")
            self.assertFalse(out.exists())
            self.assertEqual(result["diagnostics"][0]["code"], "BUILDER_INPUTS_INCOMPLETE")


if __name__ == "__main__":
    unittest.main()
