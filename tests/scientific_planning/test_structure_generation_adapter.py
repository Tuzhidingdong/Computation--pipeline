from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest
import os
import warnings
from unittest.mock import patch

import numpy as np
from ase import Atoms
from ase.io import read, write

from pipeline_contracts.scientific_planning.contracts import validate_object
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


def _schema_recipe(step: dict, *, model_type: str, plugin_id: str) -> dict:
    recipe = {
        "schema_version": "1.0.0",
        "recipe_id": "synthetic-schema-valid-recipe",
        "model_type": model_type,
        "plugin_id": plugin_id,
        "plugin_version": "1.0.0",
        "input_artifact_refs": [],
        "source_artifact_refs": [],
        "target_definition": {
            "scientific_role": "SYNTHETIC regression input only",
            "model_origin": "GENERATED",
        },
        "composition": None,
        "topology": None,
        "electronic_state": {
            "charge": None, "multiplicity": None, "spin_label": None,
            "source_evidence_refs": [],
        },
        "construction_steps": [step],
        "constraints": [],
        "validation_contract": {
            "execution_status": "NOT_EXECUTED",
            "geometry_status": "NOT_GENERATED",
            "data_classification": "SYNTHETIC",
            "required_capabilities": [{
                "capability_id": "structure_builder.transition_state_path",
                "model_type": "TRANSITION_STATE_PATH",
                "entrypoint": "build_neb_initial_path",
            }] if model_type == "TRANSITION_STATE_PATH" else [],
        },
        "source_evidence_refs": [],
        "decision_records": [],
        "evidence_gaps": [],
        "status": "READY_FOR_REVIEW",
        "provenance": {
            "source_evidence_refs": [],
            "generated_by": {"component_id": "tests.structure_generation_adapter", "version": "1.0.0"},
            "transform_sha256": "0" * 64,
        },
    }
    validate_object(recipe, "ModelRecipe")
    return recipe


def _finite_cluster_recipe(parameters: dict, expected_composition: dict | None = None) -> dict:
    target = {
        "scientific_role": "synthetic isolated unary metal-cluster API fixture",
        "model_origin": "GENERATED",
    }
    return {
        "schema_version": "1.0.0",
        "recipe_id": "synthetic-finite-cluster-recipe",
        "model_type": "FINITE_CLUSTER",
        "plugin_id": "ase_finite_metal_cluster",
        "plugin_version": "1.0.0",
        "input_artifact_refs": [],
        "source_artifact_refs": [],
        "target_definition": target,
        "composition": expected_composition,
        "topology": None,
        "electronic_state": {
            "charge": None, "multiplicity": None, "spin_label": None,
            "source_evidence_refs": [],
        },
        "construction_steps": [{
            "step_id": "synthetic-metal-cluster",
            "operation_id": "build_finite_metal_cluster",
            "inputs": ["confirmed_high_level_requirements"],
            "parameters": parameters,
            "expected_artifacts": ["candidate_structure", "builder_provenance", "readback_validation"],
        }],
        "constraints": [],
        "validation_contract": {
            "execution_status": "NOT_EXECUTED",
            "geometry_status": "NOT_GENERATED",
            "data_classification": "SYNTHETIC",
            "required_capabilities": [{
                "capability_id": "structure_builder.finite_cluster",
                "model_type": "FINITE_CLUSTER",
                "entrypoint": "build_finite_metal_cluster",
            }],
        },
        "source_evidence_refs": [],
        "decision_records": [],
        "evidence_gaps": [],
        "status": "READY_FOR_REVIEW",
        "provenance": {
            "source_evidence_refs": [],
            "generated_by": {"component_id": "tests.finite_cluster_adapter", "version": "1.0.0"},
            "transform_sha256": "0" * 64,
        },
    }


class TestStructureGenerationAdapter(unittest.TestCase):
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
            recipe = _schema_recipe({
                "step_id": "idpp-path",
                "operation_id": "build_neb_initial_path",
                "inputs": ["SYNTHETIC-INITIAL", "SYNTHETIC-FINAL"],
                "parameters": {
                    "initial_structure": first,
                    "final_structure": last,
                    "atom_mapping_initial_to_final": [0, 1, 2],
                    "number_of_images": 5,
                    "endpoint_context": _endpoint_context(),
                    "idpp": {"steps": 60, "fmax_angstrom_per_step": 0.05, "mic": False},
                    "validation": {"minimum_pair_distance_angstrom": 0.55},
                },
                "expected_artifacts": ["candidate_structure", "builder_provenance", "readback_validation"],
            }, model_type="TRANSITION_STATE_PATH", plugin_id="ase_neb_idpp")
            recipe["input_artifact_refs"] = [
                {"object_type": "DataAnalysisArtifact", "object_id": "SYNTHETIC-INITIAL",
                 "schema_version": "1.0.0", "sha256": first["artifact_sha256"]},
                {"object_type": "DataAnalysisArtifact", "object_id": "SYNTHETIC-FINAL",
                 "schema_version": "1.0.0", "sha256": last["artifact_sha256"]},
            ]
            validate_object(recipe, "ModelRecipe")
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
            receipt_line = (
                "SYNTHETIC_IDPP_BUILDER_RECEIPT "
                f"builder={candidate['builder_id']} "
                f"version={candidate['builder_version']} "
                f"sha256={candidate['sha256']} "
                f"atom_count={candidate['atom_count']} "
                f"composition={candidate['composition']} "
                f"atom_ids={candidate['atom_ids']} "
                f"readback={candidate['validation']['readback']}"
            )
            summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
            if summary_path:
                with Path(summary_path).open("a", encoding="utf-8") as summary:
                    summary.write("### Synthetic IDPP Builder regression\n\n" + receipt_line + "\n")
            warnings.warn(receipt_line, UserWarning, stacklevel=1)
            self.assertEqual(candidate["data_classification"], "SYNTHETIC")
            self.assertEqual(candidate["step_id"], "idpp-path")
            self.assertEqual(candidate["inputs"], ["SYNTHETIC-INITIAL", "SYNTHETIC-FINAL"])
            self.assertEqual(candidate["expected_artifacts"], ["candidate_structure", "builder_provenance", "readback_validation"])
            self.assertEqual(candidate["recipe_sha256"], result["provenance"]["recipe_sha256"])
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
            self.assertEqual(execution["operation_id"], "build_neb_initial_path")
            self.assertEqual(execution["inputs"], ["SYNTHETIC-INITIAL", "SYNTHETIC-FINAL"])
            self.assertEqual(execution["expected_artifacts"], ["candidate_structure", "builder_provenance", "readback_validation"])
            self.assertEqual(execution["recipe_sha256"], result["provenance"]["recipe_sha256"])
            self.assertEqual({x["artifact_id"] for x in execution["source_artifacts"]}, {"SYNTHETIC-INITIAL", "SYNTHETIC-FINAL"})
            self.assertEqual(execution["route"]["provider"], "ASE NEB + IDPP")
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



    def test_task2_planner_recipe_is_consumed_unchanged_and_runs_registered_builder_when_combined(self):
        try:
            from pipeline_contracts.scientific_planning.model_recipe_planner import plan_model_recipe_from_context
        except ImportError as exc:
            self.skipTest(f"combined Task 2 planner is not present in this checkout: {exc}")

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            initial = Atoms("OH2", positions=[[0, 0, 0], [0.9572, 0, 0], [-0.239987, 0.927297, 0]],
                            cell=[12, 12, 12], pbc=False)
            angle = np.deg2rad(24)
            rotation = np.array([[np.cos(angle), -np.sin(angle), 0],
                                 [np.sin(angle), np.cos(angle), 0], [0, 0, 1]])
            final = initial.copy()
            final.positions = initial.positions @ rotation.T + np.array([0.12, 0, 0])
            first = _source(root / "planner-initial.extxyz", initial, "SYNTHETIC-PLANNER-INITIAL")
            last = _source(root / "planner-final.extxyz", final, "SYNTHETIC-PLANNER-FINAL")

            evidence = {
                "evidence_id": "synthetic-planner-evidence",
                "source_type": "document",
                "source_uri": "synthetic://planner-fixture",
                "source_sha256": "3" * 64,
                "locator": {"kind": "fixture", "value": "synthetic-planner-test"},
                "scope": "SYNTHETIC TEST FIXTURE ONLY",
                "notes": "No scientific claim; used only for Task 2 to Task 3 adapter integration.",
            }

            def claim(field_path, value):
                return {
                    "field_path": field_path,
                    "value": value,
                    "claim_id": "claim-" + field_path.replace(".", "-"),
                    "claim_status": "CONFIRMED",
                    "evidence_ids": [evidence["evidence_id"]],
                }

            input_refs = [
                {"object_type": "DataAnalysisArtifact", "object_id": "SYNTHETIC-PLANNER-INITIAL",
                 "schema_version": "1.0.0", "sha256": first["artifact_sha256"]},
                {"object_type": "DataAnalysisArtifact", "object_id": "SYNTHETIC-PLANNER-FINAL",
                 "schema_version": "1.0.0", "sha256": last["artifact_sha256"]},
            ]
            planning_input = {
                "schema_version": "manifest-planning-input/v1",
                "project": {
                    "project_id": "synthetic-project",
                    "project_run_id": "synthetic-run-task2-task3a",
                    "manifest_sha256": "1" * 64,
                    "frozen_docx_sha256": "2" * 64,
                },
                "scientific_goals": [claim("scientific_goals.scientific_role", "Generate a synthetic IDPP test path.")],
                "systems": [claim("systems.model_type", "TRANSITION_STATE_PATH")],
                "task_intents": [claim("task_intents.task_family", "STRUCTURE")],
                "model_requirements": [
                    claim("model_requirements.initial_artifact_ref", first),
                    claim("model_requirements.final_artifact_ref", last),
                    claim("model_requirements.atom_mapping_initial_to_final", [0, 1, 2]),
                    claim("model_requirements.number_of_images", 5),
                    claim("model_requirements.endpoint_context", _endpoint_context()),
                    claim("model_requirements.idpp", {
                        "steps": 60, "fmax_angstrom_per_step": 0.05, "mic": False,
                    }),
                    claim("model_requirements.validation", {
                        "minimum_pair_distance_angstrom": 0.55,
                    }),
                ],
                "scientific_constraints": [],
                "method_requirements": [],
                "evidence_refs": [evidence],
                "input_artifact_refs": input_refs,
                "source_artifact_refs": [],
                "unresolved_or_unmapped": [],
            }
            result = plan_model_recipe_from_context(
                planning_input,
                capability_routes={
                    "TRANSITION_STATE_PATH": {
                        "status": "SUPPORTED",
                        "plugin_id": "ase_neb_idpp",
                        "provider": "ASE NEB + IDPP",
                        "entrypoint": "build_neb_initial_path",
                    }
                },
            )
            self.assertEqual(result["status"], "READY", {
                "evidence_gaps": result.get("evidence_gaps"),
                "implementation_gaps": result.get("implementation_gaps"),
                "decision_proposals": result.get("decision_proposals"),
            })
            recipe = result["model_recipe"]
            validate_object(recipe, "ModelRecipe")
            step = recipe["construction_steps"][0]
            self.assertEqual(step["operation_id"], "build_neb_initial_path")
            self.assertNotIn("operation", step)
            self.assertNotIn("builder_id", step)
            self.assertNotIn("capability", step)
            self.assertEqual(step["inputs"], [
                "confirmed_high_level_requirements", "source_artifacts_when_required",
            ])
            self.assertEqual(step["expected_artifacts"], [
                "candidate_structure", "builder_provenance", "readback_validation",
            ])
            self.assertEqual(step["parameters"]["initial_artifact_ref"]["artifact_id"],
                             "SYNTHETIC-PLANNER-INITIAL")
            self.assertEqual(step["parameters"]["final_artifact_ref"]["artifact_id"],
                             "SYNTHETIC-PLANNER-FINAL")

            execution = execute_model_recipe(recipe, output_dir=root / "planner-output")
            self.assertEqual(execution["status"], "STRUCTURES_BUILT", execution["diagnostics"])
            candidate = execution["candidate_structures"][0]
            self.assertEqual(candidate["data_classification"], "UNSPECIFIED")
            self.assertEqual(candidate["builder_id"], "neb_initial_path")
            self.assertEqual(candidate["validation"]["readback"], "PASS")
            self.assertEqual(_sha(Path(candidate["path"])), candidate["sha256"])
            self.assertEqual(candidate["atom_count"], 3)
            self.assertEqual(candidate["composition"], {"H": 2, "O": 1})
            self.assertEqual(len(candidate["atom_ids"]), 3)
            self.assertEqual(candidate["validation"]["frame_count"], 5)
            self.assertEqual(
                {x["artifact_id"] for x in candidate["source_artifacts"]},
                {"SYNTHETIC-PLANNER-INITIAL", "SYNTHETIC-PLANNER-FINAL"},
            )
            self.assertIn("ase_version=", candidate["builder_version"])
            self.assertEqual(execution["provenance"]["recipe_sha256"], candidate["recipe_sha256"])

    def test_standard_recipe_missing_capability_fails_without_side_effect(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "must-not-exist"
            recipe = _schema_recipe({
                "step_id": "missing-capability",
                "operation_id": "build_v41_explicit_atom_graph",
                "inputs": [],
                "parameters": {"model_spec": {}, "pseudopotential_valence": {}},
                "expected_artifacts": [],
            }, model_type="MOLECULE", plugin_id="custom")
            result = execute_model_recipe(recipe, output_dir=out)
            self.assertEqual(result["status"], "IMPLEMENTATION_GAP")
            self.assertFalse(out.exists())
            self.assertEqual(result["diagnostics"][0]["code"], "STEP_CAPABILITY_MISSING")

    def test_standard_recipe_unknown_operation_fails_without_side_effect(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "must-not-exist"
            recipe = _schema_recipe({
                "step_id": "unknown-operation",
                "operation_id": "invented_geometry_operation",
                "inputs": [],
                "parameters": {},
                "expected_artifacts": [],
            }, model_type="MOLECULE", plugin_id="custom")
            result = execute_model_recipe(recipe, output_dir=out)
            self.assertEqual(result["status"], "TOOL_UNAVAILABLE")
            self.assertFalse(out.exists())
            self.assertEqual(result["diagnostics"][0]["code"], "BUILDER_NOT_REGISTERED")

    def test_standard_recipe_required_parameters_missing_fails_without_side_effect(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "must-not-exist"
            recipe = _schema_recipe({
                "step_id": "missing-smiles",
                "operation_id": "build_molecule_conformer_from_smiles",
                "inputs": [],
                "parameters": {},
                "expected_artifacts": [],
            }, model_type="MOLECULE", plugin_id="rdkit_conformer")
            result = execute_model_recipe(recipe, output_dir=out)
            self.assertEqual(result["status"], "IMPLEMENTATION_GAP")
            self.assertFalse(out.exists())
            self.assertEqual(result["diagnostics"][0]["code"], "BUILDER_INPUTS_INCOMPLETE")

    def test_standard_recipe_wrong_model_route_fails_without_side_effect(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "must-not-exist"
            recipe = _schema_recipe({
                "step_id": "molecule-as-crystal",
                "operation_id": "build_molecule_conformer_from_smiles",
                "inputs": [],
                "parameters": {"smiles": "CCO", "random_seed": 314159},
                "expected_artifacts": [],
            }, model_type="CRYSTAL", plugin_id="rdkit_conformer")
            result = execute_model_recipe(recipe, output_dir=out)
            self.assertEqual(result["status"], "TOOL_UNAVAILABLE")
            self.assertFalse(out.exists())
            self.assertEqual(result["diagnostics"][0]["code"], "STRUCTURE_ROUTE_MISMATCH")


    def test_real_ase_icosahedron_cluster_uses_registered_route_and_readback(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "cluster-output"
            recipe = _finite_cluster_recipe({
                "shape": "icosahedron",
                "element": "Cu",
                "lattice_constant_angstrom": 3.615,
                "vacuum_angstrom": 5.0,
                "number_of_shells": 2,
            }, expected_composition={"Cu": 13})
            result = execute_model_recipe(recipe, output_dir=root)
            self.assertEqual(result["status"], "STRUCTURES_BUILT", result["diagnostics"])
            candidate = result["candidate_structures"][0]
            self.assertEqual(candidate["data_classification"], "SYNTHETIC")
            self.assertEqual(candidate["builder_id"], "ase_finite_metal_cluster")
            self.assertEqual(candidate["atom_count"], 13)
            self.assertEqual(candidate["composition"], {"Cu": 13})
            self.assertEqual(candidate["validation"]["readback"], "PASS")
            self.assertEqual(candidate["validation"]["pbc"], [False, False, False])
            self.assertEqual(
                candidate["validation"]["builder_validation"]["cartesian_coordinate_tolerance_angstrom"],
                1e-8,
            )
            self.assertLessEqual(
                candidate["validation"]["builder_validation"]["max_cartesian_coordinate_delta_angstrom"],
                1e-8,
            )
            self.assertEqual(len(candidate["atom_ids"]), 13)
            self.assertTrue(all(value.startswith(candidate["candidate_id"] + ":atom:") for value in candidate["atom_ids"]))
            self.assertEqual(_sha(Path(candidate["path"])), candidate["sha256"])
            self.assertIn("ase_version=", candidate["builder_version"])
            self.assertEqual(result["provenance"]["builder_executions"][0]["route"]["provider"],
                             "ASE native ase.cluster constructors (unary isolated clusters only)")
            warnings.warn(
                f"SYNTHETIC_CLUSTER_OUTPUT_SHA256={candidate['sha256']} "
                f"ATOM_COUNT={candidate['atom_count']} COMPOSITION={candidate['composition']}",
                UserWarning,
            )

    def test_finite_cluster_scale_meaning_matches_generated_first_shell_distance(self):
        from pipeline_contracts.model_plugins.structure import build_finite_metal_cluster

        cases = (
            {
                "scale_value_angstrom": 2.56,
                "scale_meaning": "nearest_neighbor_distance",
                "lattice_structure": "fcc",
                "expected_lattice_constant": 2.56 * 2.0 ** 0.5,
                "expected_nearest_neighbor": 2.56,
            },
            {
                "lattice_constant_angstrom": 3.615,
                "scale_meaning": "fcc_lattice_constant",
                "lattice_structure": "fcc",
                "expected_lattice_constant": 3.615,
                "expected_nearest_neighbor": 3.615 / 2.0 ** 0.5,
            },
        )
        with tempfile.TemporaryDirectory() as temp:
            for index, case in enumerate(cases):
                with self.subTest(scale_meaning=case["scale_meaning"]):
                    parameters = {
                        "shape": "icosahedron",
                        "element": "Cu",
                        "vacuum_padding_per_side_angstrom": 5.0,
                        "number_of_shells": 2,
                        "expected_composition": {"Cu": 13},
                        **{key: value for key, value in case.items() if not key.startswith("expected_")},
                    }
                    output = Path(temp) / f"scale-{index}.extxyz"
                    result = build_finite_metal_cluster(parameters, output_path=output)
                    self.assertEqual(result["status"], "STRUCTURE_BUILT_FOR_REVIEW", result)
                    report = result["validation"]["nearest_neighbor_distance_validation"]
                    self.assertEqual(report["status"], "PASS")
                    self.assertAlmostEqual(
                        report["expected_nearest_neighbor_distance_angstrom"],
                        case["expected_nearest_neighbor"],
                        places=7,
                    )
                    self.assertAlmostEqual(
                        report["observed_nearest_neighbor_distance_angstrom"],
                        case["expected_nearest_neighbor"],
                        places=5,
                    )
                    self.assertAlmostEqual(
                        result["provenance"]["resolved_lattice_constant_angstrom"],
                        case["expected_lattice_constant"],
                        places=7,
                    )

    def test_finite_cluster_builder_rejects_compressed_first_shell_even_above_steric_cutoff(self):
        import ase.cluster
        from pipeline_contracts.model_plugins.structure import build_finite_metal_cluster

        original = ase.cluster.Icosahedron

        def compressed_constructor(*args, **kwargs):
            atoms = original(*args, **kwargs)
            center = atoms.get_positions().mean(axis=0)
            atoms.set_positions(center + (atoms.get_positions() - center) * 0.5)
            return atoms

        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "compressed.extxyz"
            parameters = {
                "shape": "icosahedron",
                "element": "Cu",
                "scale_value_angstrom": 2.56,
                "scale_meaning": "nearest_neighbor_distance",
                "lattice_structure": "fcc",
                "vacuum_padding_per_side_angstrom": 5.0,
                "number_of_shells": 2,
            }
            with patch.object(ase.cluster, "Icosahedron", compressed_constructor):
                result = build_finite_metal_cluster(parameters, output_path=output)
            self.assertNotEqual(result["status"], "STRUCTURE_BUILT_FOR_REVIEW")
            message = " ".join(result.get("errors", []) + result.get("decision_required", []))
            self.assertIn("nearest-neighbor distance", message.lower())
            self.assertFalse(output.exists())

    def test_finite_cluster_actual_composition_mismatch_writes_no_structure_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "cluster-output"
            recipe = _finite_cluster_recipe({
                "shape": "icosahedron",
                "element": "Cu",
                "lattice_constant_angstrom": 3.615,
                "vacuum_angstrom": 5.0,
                "number_of_shells": 2,
            }, expected_composition={"Cu": 12})
            result = execute_model_recipe(recipe, output_dir=root)
            self.assertEqual(result["status"], "IMPLEMENTATION_GAP", result["diagnostics"])
            self.assertTrue(root.exists())
            self.assertEqual(list(root.rglob("*.extxyz")), [])

    def test_finite_cluster_binary_composition_is_rejected_before_output_creation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "cluster-output"
            recipe = _finite_cluster_recipe({
                "shape": "icosahedron",
                "element": "Cu",
                "lattice_constant_angstrom": 3.615,
                "vacuum_angstrom": 5.0,
                "number_of_shells": 2,
            }, expected_composition={"Cu": 12, "Sn": 1})
            result = execute_model_recipe(recipe, output_dir=root)
            self.assertEqual(result["status"], "IMPLEMENTATION_GAP", result["diagnostics"])
            self.assertFalse(root.exists())
            self.assertEqual(result["diagnostics"][0]["code"], "FINITE_CLUSTER_INPUTS_INVALID")

    def test_wulff_route_requires_explicit_surface_energies_before_output_creation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "cluster-output"
            recipe = _finite_cluster_recipe({
                "shape": "wulff",
                "element": "Cu",
                "lattice_constant_angstrom": 3.615,
                "vacuum_angstrom": 5.0,
                "surfaces": [[1, 0, 0], [1, 1, 0], [1, 1, 1]],
                "target_atom_count": 13,
                "lattice_structure": "fcc",
                "rounding": "closest",
            })
            result = execute_model_recipe(recipe, output_dir=root)
            self.assertEqual(result["status"], "IMPLEMENTATION_GAP", result["diagnostics"])
            self.assertFalse(root.exists())

    def test_native_ase_decahedron_octahedron_and_wulff_apis_are_callable(self):
        from pipeline_contracts.model_plugins.structure import build_finite_metal_cluster

        cases = [
            ("decahedron", {
                "shape": "decahedron", "element": "Cu",
                "lattice_constant_angstrom": 3.615, "vacuum_angstrom": 5.0,
                "p": 2, "q": 1, "r": 0,
            }),
            ("octahedron", {
                "shape": "octahedron", "element": "Cu",
                "lattice_constant_angstrom": 3.615, "vacuum_angstrom": 5.0,
                "length": 3, "cutoff": 0,
            }),
            ("wulff", {
                "shape": "wulff", "element": "Cu",
                "lattice_constant_angstrom": 3.615, "vacuum_angstrom": 5.0,
                "surfaces": [[1, 0, 0], [1, 1, 0], [1, 1, 1]],
                "surface_energies_ev_angstrom2": [1.0, 1.2, 1.4],
                "target_atom_count": 13, "lattice_structure": "fcc", "rounding": "closest",
            }),
        ]
        with tempfile.TemporaryDirectory() as temp:
            for name, parameters in cases:
                with self.subTest(shape=name):
                    output = Path(temp) / f"{name}.extxyz"
                    result = build_finite_metal_cluster(parameters, output_path=output)
                    self.assertEqual(result["status"], "STRUCTURE_BUILT_FOR_REVIEW", result)
                    self.assertTrue(output.is_file())
                    self.assertEqual(result["provenance"]["pbc"], [False, False, False])
                    self.assertEqual(result["provenance"]["composition"], {"Cu": result["provenance"]["atom_count"]})
                    self.assertTrue(result["provenance"]["output_sha256"])
                    warnings.warn(
                        f"SYNTHETIC_{name.upper()}_OUTPUT_SHA256={result['provenance']['output_sha256']} "
                        f"ATOM_COUNT={result['provenance']['atom_count']}",
                        UserWarning,
                    )


    def test_unapproved_draft_finite_cluster_recipe_is_blocked_without_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "cluster-output"
            recipe = _finite_cluster_recipe({
                "shape": "icosahedron",
                "element": "Cu",
                "lattice_constant_angstrom": 3.615,
                "vacuum_angstrom": 5.0,
                "number_of_shells": 2,
            }, expected_composition={"Cu": 13})
            recipe["status"] = "DRAFT"
            result = execute_model_recipe(recipe, output_dir=root)
            self.assertEqual(result["status"], "IMPLEMENTATION_GAP")
            self.assertFalse(root.exists())
            self.assertEqual(result["diagnostics"][0]["code"], "RECIPE_NOT_EXECUTABLE")

    def test_finite_cluster_missing_shape_parameter_is_blocked_before_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "cluster-output"
            recipe = _finite_cluster_recipe({
                "shape": "icosahedron",
                "element": "Cu",
                "lattice_constant_angstrom": 3.615,
                "vacuum_angstrom": 5.0,
            }, expected_composition={"Cu": 13})
            result = execute_model_recipe(recipe, output_dir=root)
            self.assertEqual(result["status"], "IMPLEMENTATION_GAP", result["diagnostics"])
            self.assertFalse(root.exists())
            self.assertEqual(result["diagnostics"][0]["code"], "FINITE_CLUSTER_INPUTS_INVALID")

    def test_supplied_structure_artifact_import_uses_external_sha_pinned_input_and_readback(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = root / "user-supplied.extxyz"
            artifact_id = "ART-USER-STRUCTURE-001"
            _source(
                source_path,
                Atoms("Cu2", positions=[[0.0, 0.0, 0.0], [2.2, 0.0, 0.0]]),
                artifact_id,
            )
            digest = _sha(source_path)
            recipe = _schema_recipe({
                "step_id": "import-existing-structure-001",
                "operation_id": "load_structure_model",
                "inputs": ["registered_input_artifact_refs"],
                "parameters": {
                    "structure_type": "MOLECULE",
                    "artifact_id": artifact_id,
                },
                "expected_artifacts": ["verified_input_structure", "source_readback_provenance"],
            }, model_type="MOLECULE", plugin_id="rdkit_conformer")
            recipe["target_definition"]["model_origin"] = "SUPPLIED"
            recipe["input_artifact_refs"] = [{
                "object_type": "DataAnalysisArtifact",
                "object_id": artifact_id,
                "schema_version": "1.0.0",
                "sha256": digest,
            }]
            recipe["composition"] = {"Cu": 2}
            recipe["validation_contract"]["required_capabilities"] = [{
                "capability_id": "structure_builder.molecule",
                "model_type": "MOLECULE",
                "entrypoint": "load_structure_model",
            }]
            validate_object(recipe, "ModelRecipe")

            output = root / "import-output"
            result = execute_model_recipe(
                recipe,
                output_dir=output,
                external_inputs={
                    artifact_id: {"path": str(source_path), "sha256": digest},
                },
            )

            self.assertEqual(result["status"], "STRUCTURES_BUILT", result["diagnostics"])
            self.assertEqual(len(result["candidate_structures"]), 1)
            candidate = result["candidate_structures"][0]
            self.assertEqual(candidate["builder_id"], "ase_structure_loader")
            self.assertEqual(candidate["composition"], {"Cu": 2})
            self.assertEqual(candidate["validation"]["status"], "PASS")
            self.assertEqual(candidate["validation"]["readback"], "PASS")
            self.assertEqual(candidate["source_artifacts"], [{
                "artifact_id": artifact_id,
                "artifact_sha256": digest,
                "object_type": "DataAnalysisArtifact",
            }])
            output_path = Path(candidate["path"])
            self.assertTrue(output_path.is_file())
            self.assertEqual(_sha(output_path), candidate["sha256"])

    def test_supplied_structure_artifact_sha_mismatch_fails_before_creating_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = root / "user-supplied.extxyz"
            artifact_id = "ART-USER-STRUCTURE-SHA-MISMATCH"
            _source(
                source_path,
                Atoms("Cu", positions=[[0.0, 0.0, 0.0]]),
                artifact_id,
            )
            actual_digest = _sha(source_path)
            recipe = _schema_recipe({
                "step_id": "import-existing-structure-001",
                "operation_id": "load_structure_model",
                "inputs": ["registered_input_artifact_refs"],
                "parameters": {
                    "structure_type": "MOLECULE",
                    "artifact_id": artifact_id,
                },
                "expected_artifacts": ["verified_input_structure", "source_readback_provenance"],
            }, model_type="MOLECULE", plugin_id="rdkit_conformer")
            recipe["target_definition"]["model_origin"] = "SUPPLIED"
            recipe["input_artifact_refs"] = [{
                "object_type": "DataAnalysisArtifact",
                "object_id": artifact_id,
                "schema_version": "1.0.0",
                "sha256": actual_digest,
            }]
            recipe["validation_contract"]["required_capabilities"] = [{
                "capability_id": "structure_builder.molecule",
                "model_type": "MOLECULE",
                "entrypoint": "load_structure_model",
            }]
            validate_object(recipe, "ModelRecipe")

            output = root / "must-not-exist"
            result = execute_model_recipe(
                recipe,
                output_dir=output,
                external_inputs={
                    artifact_id: {"path": str(source_path), "sha256": "0" * 64},
                },
            )
            self.assertEqual(result["status"], "IMPLEMENTATION_GAP", result["diagnostics"])
            self.assertEqual(result["diagnostics"][0]["code"], "STRUCTURE_ARTIFACT_SHA_MISMATCH")
            self.assertFalse(output.exists())

if __name__ == "__main__":
    unittest.main()
