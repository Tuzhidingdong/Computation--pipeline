from __future__ import annotations

from collections import Counter
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
import warnings
from unittest.mock import patch

import numpy as np
import pytest

pytest.importorskip("ase")
pytest.importorskip("acat")

from ase import Atoms
from ase.io import read, write

from pipeline_contracts.model_plugins.structure.acat_ordering import (
    _count_site_assignment_upper_bound,
    _estimate_generation_budget,
    acat_runtime_status,
    build_multielement_cluster_orderings,
)
from pipeline_contracts.model_plugins.structure.adapters import plugin_routes
from pipeline_contracts.scientific_planning.structure_generation_adapter import execute_model_recipe


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed(root: Path) -> dict:
    path = root / "synthetic_ni6_seed.extxyz"
    atoms = Atoms(
        symbols=["Ni"] * 6,
        # A connected, deliberately asymmetric six-site cluster. Adjacent
        # Ni-Ni distances form a path-like nearest-neighbour graph while the
        # distinct z coordinates yield six explicit planar symmetry groups.
        positions=[
            [0.0, 0.0, 0.0],
            [2.4, 0.2, 0.1],
            [2.6, 2.5, 0.3],
            [5.0, 2.7, 0.6],
            [5.2, 5.0, 1.0],
            [7.7, 5.3, 1.5],
        ],
        cell=[20.0, 20.0, 20.0],
        pbc=False,
    )
    write(str(path), atoms, format="extxyz")
    digest = _sha(path)
    return {
        "path": str(path),
        "sha256": digest,
        "artifact_id": "synthetic:ni6-seed-template",
        "artifact_sha256": digest,
    }


def _seed_with_atom_count(root: Path, atom_count: int) -> dict:
    path = root / f"synthetic_ni{atom_count}_seed.extxyz"
    atoms = Atoms(
        symbols=["Ni"] * atom_count,
        positions=[[float(index) * 2.4, 0.0, 0.0] for index in range(atom_count)],
        cell=[max(20.0, atom_count * 3.0)] * 3,
        pbc=False,
    )
    write(str(path), atoms, format="extxyz")
    digest = _sha(path)
    return {
        "path": str(path),
        "sha256": digest,
        "artifact_id": f"synthetic:ni{atom_count}-seed-template",
        "artifact_sha256": digest,
    }


def _arguments(seed: dict) -> dict:
    return {
        "seed_template": seed,
        "composition": {"Ni": 3, "Pt": 3},
        "eligible_site_indices": [0, 1, 2, 3, 4, 5],
        "symmetry": "planar",
        "cutoff": 0.05,
        "run_mode": "systematic",
        "max_candidates": 4,
    }


def _recipe(seed: dict) -> dict:
    return {
        "schema_version": "1.0.0",
        "recipe_id": "synthetic-acat-ordering-recipe",
        "model_type": "FINITE_CLUSTER",
        "plugin_id": "acat_multi_element_cluster_ordering",
        "plugin_version": "1.0.0",
        "input_artifact_refs": [],
        "source_artifact_refs": [],
        "target_definition": {
            "scientific_role": "synthetic Ni-Pt ordering fixture only",
            "model_origin": "GENERATED",
        },
        "composition": {"Ni": 3, "Pt": 3},
        "topology": None,
        "electronic_state": {
            "charge": None, "multiplicity": None, "spin_label": None,
            "source_evidence_refs": [],
        },
        "construction_steps": [{
            "step_id": "synthetic-acat-ordering",
            "operation_id": "build_multielement_cluster_orderings",
            "inputs": ["verified_seed_template"],
            "parameters": {
                **_arguments(seed),
            },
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
                "entrypoint": "build_multielement_cluster_orderings",
            }],
        },
        "source_evidence_refs": [],
        "decision_records": [],
        "evidence_gaps": [],
        "status": "READY_FOR_REVIEW",
        "provenance": {
            "source_evidence_refs": [],
            "generated_by": {"component_id": "tests.acat_ordering", "version": "1.0.0"},
            "transform_sha256": "0" * 64,
        },
    }


class TestOptionalACATOrdering(unittest.TestCase):
    def test_runtime_reports_actual_public_api_and_numpy_compatibility(self):
        runtime = acat_runtime_status()
        self.assertTrue(runtime["available"], runtime)
        self.assertEqual(runtime["acat_version"], "2.0.3")
        self.assertEqual(runtime["generator_class"], "acat.build.ordering.SymmetricClusterOrderingGenerator")
        self.assertIn("numpy_ninf_compatibility_shim", runtime)
        self.assertTrue(hasattr(np, "NINF"))

    def test_actual_acat_api_generates_distinct_exact_composition_candidates(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            seed = _seed(root)
            original = read(seed["path"])
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always", ResourceWarning)
                result = build_multielement_cluster_orderings(_arguments(seed), output_dir=root / "unused")
            writer_warnings = [
                warning for warning in caught
                if issubclass(warning.category, ResourceWarning)
                and "orderings.traj" in str(warning.message)
            ]
            self.assertEqual(writer_warnings, [])
            self.assertEqual(result["status"], "CANDIDATES_READY_FOR_REVIEW", result)
            candidates = result["candidates"]
            self.assertGreaterEqual(len(candidates), 2)
            self.assertLessEqual(len(candidates), 4)
            signatures = set()
            for candidate in candidates:
                mapping = candidate["structure"]
                self.assertEqual(mapping["atom_count"], 6)
                self.assertEqual(Counter(mapping["species"]), Counter({"Ni": 3, "Pt": 3}))
                self.assertEqual(mapping["positions_angstrom"], original.positions.tolist())
                self.assertEqual(mapping["periodic_boundary_conditions"], [False, False, False])
                self.assertEqual(candidate["validation"]["status"], "PASS")
                self.assertEqual(len(candidate["validation"]["atom_identity_mapping"]), 6)
                signatures.add(tuple(mapping["species"]))
            self.assertEqual(len(signatures), len(candidates))
            self.assertEqual(result["provenance"]["asap3_used"], False)
            self.assertEqual(result["provenance"]["parameters"]["run_mode"], "systematic")
            self.assertEqual(result["provenance"]["parameters"]["acat_run_unique_flag"], False)
            deduplication = result["provenance"]["parameters"]["unique_deduplication"]
            self.assertIn("WLGraphComparator", deduplication)
            self.assertIn("WL-equivalent", deduplication)
            self.assertIn("not exact graph-isomorphism proof", deduplication.lower())
            self.assertEqual(result["provenance"]["parameters"]["deduplication_semantics"], "WL-equivalent")
            self.assertEqual(result["provenance"]["parameters"]["max_gen"], 4)
            self.assertEqual(result["validation"]["raw_trajectory_frame_limit"], 4)
            self.assertLessEqual(result["validation"]["raw_trajectory_frames_seen"], 4)
            budget = result["provenance"]["resource_budget"]
            self.assertEqual(budget["assignment_upper_bound"], 20)
            self.assertLessEqual(budget["estimated_trajectory_bytes"], budget["max_trajectory_bytes"])
            self.assertLessEqual(budget["estimated_working_memory_bytes"], budget["max_working_memory_bytes"])
            self.assertIsNone(result["provenance"]["parameters"]["random_seed"])

    def test_small_resource_budget_passes_and_large_multinomial_saturates(self):
        budget = _estimate_generation_budget(
            atom_count=6,
            eligible_site_count=6,
            eligible_counts={"Ni": 3, "Pt": 3},
            max_candidates=4,
        )
        self.assertTrue(budget["accepted"], budget)
        self.assertEqual(budget["assignment_upper_bound"], 20)
        self.assertEqual(budget["frame_limit"], 4)
        self.assertLessEqual(budget["estimated_trajectory_bytes"], budget["max_trajectory_bytes"])
        self.assertLessEqual(budget["estimated_working_memory_bytes"], budget["max_working_memory_bytes"])
        self.assertEqual(
            _count_site_assignment_upper_bound(2000, {"Ni": 1000, "Pt": 1000}),
            100_001,
        )

    def test_oversized_preflight_rejects_before_acat_generator_or_tempdir(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            seed = _seed_with_atom_count(root, 120)
            args = _arguments(seed)
            args["composition"] = {"Ni": 119, "Pt": 1}
            args["eligible_site_indices"] = list(range(120))
            args["max_candidates"] = 500
            with (
                patch("acat.build.ordering.SymmetricClusterOrderingGenerator") as generator_class,
                patch("pipeline_contracts.model_plugins.structure.acat_ordering.tempfile.mkdtemp") as make_tempdir,
            ):
                result = build_multielement_cluster_orderings(args, output_dir=root / "unused")
            self.assertEqual(result["status"], "NEEDS_DECISION")
            self.assertIn("estimated working memory", " ".join(result["decision_required"]).lower())
            self.assertEqual(result["candidates"], [])
            generator_class.assert_not_called()
            make_tempdir.assert_not_called()
            self.assertFalse((root / "unused").exists())

    def test_assignment_space_overflow_fails_closed_even_with_small_candidate_cap(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            seed = _seed_with_atom_count(root, 40)
            args = _arguments(seed)
            args["composition"] = {"Ni": 20, "Pt": 20}
            args["eligible_site_indices"] = list(range(40))
            args["max_candidates"] = 1
            with patch("acat.build.ordering.SymmetricClusterOrderingGenerator") as generator_class:
                result = build_multielement_cluster_orderings(args, output_dir=root / "unused")
            self.assertEqual(result["status"], "NEEDS_DECISION")
            self.assertIn("assignment upper bound", " ".join(result["decision_required"]).lower())
            generator_class.assert_not_called()

    def test_generator_failure_cleans_temporary_trajectory_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            seed = _seed(root)
            before = set(Path(tempfile.gettempdir()).glob("pipeline-acat-ordering-*"))
            with patch(
                "acat.build.ordering.SymmetricClusterOrderingGenerator.run",
                side_effect=RuntimeError("synthetic generator failure"),
            ):
                result = build_multielement_cluster_orderings(_arguments(seed), output_dir=root / "unused")
            after = set(Path(tempfile.gettempdir()).glob("pipeline-acat-ordering-*"))
            self.assertEqual(result["status"], "FAILED")
            self.assertIn("synthetic generator failure", result["errors"][0])
            self.assertEqual(after - before, set())

    def test_wrong_artifact_sha_noninteger_composition_and_bad_indices_write_no_candidates(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            seed = _seed(root)
            cases = []
            wrong_sha = dict(seed, artifact_sha256="0" * 64)
            cases.append((_arguments(wrong_sha), "SHA"))
            noninteger = _arguments(seed)
            noninteger["composition"] = {"Ni": 3, "Pt": 2.5}
            cases.append((noninteger, "integer"))
            bad_indices = _arguments(seed)
            bad_indices["eligible_site_indices"] = [0, 1, 1, 3, 4, 5]
            cases.append((bad_indices, "unique"))
            for args, marker in cases:
                with self.subTest(marker=marker):
                    result = build_multielement_cluster_orderings(args, output_dir=root / "unused")
                    self.assertEqual(result["status"], "NEEDS_DECISION")
                    self.assertEqual(result["candidates"], [])
                    self.assertIn(marker.lower(), " ".join(result.get("decision_required", [])).lower())

    def test_stochastic_mode_and_unbounded_or_excessive_generation_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            seed = _seed(root)
            args = _arguments(seed)
            args["run_mode"] = "stochastic"
            result = build_multielement_cluster_orderings(args, output_dir=root / "unused")
            self.assertEqual(result["status"], "NEEDS_DECISION")
            self.assertEqual(result["candidates"], [])
            args = _arguments(seed)
            args["max_candidates"] = 501
            result = build_multielement_cluster_orderings(args, output_dir=root / "unused")
            self.assertEqual(result["status"], "NEEDS_DECISION")
            self.assertEqual(result["candidates"], [])

    def test_optional_route_is_unavailable_cleanly_without_acat(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            seed = _seed(root)
            with patch(
                "pipeline_contracts.model_plugins.structure.acat_ordering.acat_runtime_status",
                return_value={"available": False, "reason": "ACAT deliberately hidden in test"},
            ):
                result = build_multielement_cluster_orderings(_arguments(seed), output_dir=root / "unused")
            self.assertEqual(result["status"], "TOOL_UNAVAILABLE")
            self.assertIn("deliberately hidden", result["reason"])

    def test_registered_route_uses_optional_acat_capability(self):
        route = plugin_routes()["multi-element cluster ordering"]
        self.assertEqual(route["status"], "SUPPORTED", route)
        self.assertEqual(route["entrypoint"], "build_multielement_cluster_orderings")
        self.assertIn("acat==2.0.3", route["dependencies"])

    def test_modelrecipe_end_to_end_persists_candidates_and_reuses_exact_retry(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            seed = _seed(root)
            recipe = _recipe(seed)
            output = root / "generated"
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always", ResourceWarning)
                result = execute_model_recipe(recipe, output_dir=output)
            writer_warnings = [
                warning for warning in caught
                if issubclass(warning.category, ResourceWarning)
                and "orderings.traj" in str(warning.message)
            ]
            self.assertEqual(writer_warnings, [])
            self.assertEqual(result["status"], "STRUCTURES_BUILT", result["diagnostics"])
            candidates = result["candidate_structures"]
            self.assertGreaterEqual(len(candidates), 2)
            for candidate in candidates:
                self.assertEqual(candidate["composition"], {"Ni": 3, "Pt": 3})
                self.assertEqual(candidate["validation"]["status"], "PASS")
                self.assertEqual(_sha(Path(candidate["path"])), candidate["sha256"])
                reread = read(candidate["path"])
                self.assertEqual(Counter(reread.get_chemical_symbols()), Counter({"Ni": 3, "Pt": 3}))
            # A second identical call must reuse the immutable receipt, not overwrite files.
            second = execute_model_recipe(recipe, output_dir=output)
            self.assertEqual(second["status"], "STRUCTURES_BUILT", second["diagnostics"])
            self.assertTrue(second["provenance"].get("idempotent_reuse"))

    def test_synthetic_fixture_emits_stable_candidate_file_hashes_for_ci(self):
        export = os.environ.get("ACAT_ORDERING_ARTIFACT_DIR")
        if not export:
            self.skipTest("CI artifact directory is not configured")
        output = Path(export)
        self.assertFalse(output.exists(), "CI artifact output must be new for this exact run")
        output.mkdir(parents=True)
        seed = _seed(output)
        recipe = _recipe(seed)
        result = execute_model_recipe(recipe, output_dir=output / "generated")
        self.assertEqual(result["status"], "STRUCTURES_BUILT", result["diagnostics"])
        report = {
            "tested_recipe_sha256": result["provenance"]["recipe_sha256"],
            "candidate_structures": [
                {
                    "candidate_id": item["candidate_id"],
                    "sha256": item["sha256"],
                    "atom_count": item["atom_count"],
                    "composition": item["composition"],
                    "path": str(Path(item["path"]).relative_to(output)),
                }
                for item in result["candidate_structures"]
            ],
        }
        report_path = output / "acat_synthetic_artifact_manifest.json"
        report_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.assertTrue(all(len(item["sha256"]) == 64 for item in report["candidate_structures"]))


if __name__ == "__main__":
    unittest.main()
