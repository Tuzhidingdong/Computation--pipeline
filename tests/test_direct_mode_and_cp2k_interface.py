from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline_contracts.cp2k_ast_builder import (
    CP2KASTError,
    parse_to_ast,
    serialize_ast,
    upsert_interface_sections,
)
from pipeline_contracts.direct_mode import (
    direct_build_input,
    direct_check_input,
    direct_list_plugins,
)
_generator_path = Path(__file__).with_name("generate_cp2k_2025_2_validation_decks.py")
_generator_spec = importlib.util.spec_from_file_location("cp2k_2025_2_validation_decks", _generator_path)
_generator_module = importlib.util.module_from_spec(_generator_spec)
assert _generator_spec is not None and _generator_spec.loader is not None
_generator_spec.loader.exec_module(_generator_module)
ENERGY_DECK = _generator_module.ENERGY_DECK
GEO_OPT_DECK = _generator_module.GEO_OPT_DECK


class _StubCP2KBuilder:
    def __init__(self, **_kwargs):
        pass

    def build_finite_system(self, **_kwargs):
        return GEO_OPT_DECK


class DirectModeAndCP2KInterfaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.structure = self.root / "h2.extxyz"
        self.structure.write_text(
            "2\nH2 direct-mode fixture\nH 1.0 1.0 1.0\nH 1.74 1.0 1.0\n",
            encoding="utf-8",
        )
        self.cell = {
            "a": 14.0, "b": 14.0, "c": 14.0,
            "alpha": 90.0, "beta": 90.0, "gamma": 90.0,
        }

    def tearDown(self):
        self.temp.cleanup()

    def _cp2k_spec(self):
        return {
            "operation": "cp2k.geo_opt",
            "cp2k_version": "2025.2",
            "structure": {"cell": self.cell, "fixed_atom_indices": [0]},
            "method": {
                "xc": "PBE",
                "basis_set": "DZVP-MOLOPT-SR-GTH",
                "pseudopotential": "GTH-PBE-q1",
                "basis_set_file_name": "BASIS_MOLOPT",
                "potential_file_name": "GTH_POTENTIALS",
                "cutoff_ry": 400,
                "rel_cutoff_ry": 60,
                "scf": {"method": "OT", "eps_scf": 1.0e-6, "max_scf": 80},
                "charge": 0,
                "multiplicity": 1,
                "cell_periodicity": "NONE",
                "poisson_periodicity": "NONE",
                "poisson_solver": "WAVELET",
                "uks": True,
                "center_coordinates": False,
                "sccs": {"method": "ANDREUSSI", "relative_permittivity": 78.36, "max_iter": 100},
                "fixed_atom_indices": [0],
                "restart_history": {"each_geo_opt": 5},
            },
            "resources": {"nprocs": 1},
            "chem_scitoolkit_source_root": "stub-pinned-checkout",
        }

    def _orca_spec(self):
        return {
            "operation": "orca.sp",
            "method": {
                "functional": "PBE",
                "basis_set": "def2-SVP",
                "charge": 0,
                "multiplicity": 1,
                "solvent": "none",
                "orca_version_dialect": "orca_6",
            },
            "resources": {"nprocs": 1},
        }

    def _lammps_spec(self):
        potential = self.root / "H.eam.alloy"
        potential.write_text("synthetic test-only EAM payload\n", encoding="utf-8")
        digest = hashlib.sha256(potential.read_bytes()).hexdigest()
        return {
            "operation": "lammps.minimize",
            "target_lammps_version": "22 Jul 2025",
            "runtime_packages": ["MANYBODY"],
            "structure": {
                "cell": {"bounds": [[0, 10], [0, 10], [0, 10]]},
            },
            "md_profile": {
                "units": "metal",
                "atom_style": "atomic",
                "boundary": ["f", "f", "f"],
                "ensemble": {
                    "kind": "minimize",
                    "parameters": {
                        "thermo_every": 10,
                        "etol": 0.0,
                        "ftol": 0.0,
                        "maxiter": 10,
                        "maxeval": 20,
                    },
                },
                "atom_masses": {"H": 1.008},
                "force_field": {
                    "family": "eam",
                    "pair_style": "eam/alloy",
                    "pair_coeff": ["* * H.eam.alloy H"],
                    "required_packages": ["MANYBODY"],
                    "files": [{
                        "path": str(potential),
                        "input_name": "H.eam.alloy",
                        "sha256": digest,
                        "role": "potential",
                    }],
                },
                "dry_run": True,
            },
        }

    def test_cp2k_interface_sections_are_native_and_schema_placed(self):
        tree = parse_to_ast(ENERGY_DECK)
        tree.setdefault("motion", {})
        upsert_interface_sections(
            tree,
            sccs={
                "method": "ANDREUSSI",
                "dielectric_constant": 78.36,
                "alpha": 0.0,
                "beta": 0.0,
                "gamma": 0.0,
                "eps_sccs": 1.0e-6,
                "max_iter": 100,
            },
            fixed_atom_indices=[0, 1],
            atom_count=2,
            components_to_fix="XYZ",
            restart_history={"each_geo_opt": 5},
        )
        deck = serialize_ast(tree)
        self.assertIn("&SCCS", deck)
        self.assertIn("&SCCS .TRUE.", deck)
        self.assertIn("RELATIVE_PERMITTIVITY", deck)
        self.assertIn("&CONSTRAINT", deck)
        self.assertIn("&FIXED_ATOMS", deck)
        self.assertIn("COMPONENTS_TO_FIX XYZ", deck)
        self.assertIn("LIST 1 2", deck)
        self.assertIn("&MOTION", deck)
        self.assertIn("&PRINT", deck)
        self.assertIn("&RESTART_HISTORY ON", deck)
        self.assertIn("&EACH", deck)
        self.assertIn("GEO_OPT 5", deck)

        disabled = parse_to_ast(ENERGY_DECK)
        upsert_interface_sections(
            disabled, restart_history={"enabled": False},
        )
        disabled_deck = serialize_ast(disabled)
        self.assertIn("&RESTART_HISTORY OFF", disabled_deck)

    def test_cp2k_interface_sections_reject_boolean_sccs_and_bad_fixed_indices(self):
        tree = parse_to_ast(ENERGY_DECK)
        with self.assertRaises(CP2KASTError):
            upsert_interface_sections(tree, sccs=True)
        with self.assertRaises(CP2KASTError):
            upsert_interface_sections(tree, sccs={"enabled": True})
        with self.assertRaises(CP2KASTError):
            upsert_interface_sections(tree, fixed_atom_indices=[2], atom_count=2)
        with self.assertRaises(CP2KASTError):
            upsert_interface_sections(tree, fixed_atom_indices=[True], atom_count=2)
        with self.assertRaisesRegex(CP2KASTError, "duplicate atom index 0"):
            upsert_interface_sections(tree, fixed_atom_indices=[0, 0], atom_count=2)
        with self.assertRaises(CP2KASTError):
            upsert_interface_sections(
                tree, restart_history={"enabled": False, "each_geo_opt": 3},
            )

    def test_cp2k_direct_backend_generates_interface_controls_and_receipt(self):
        spec = self._cp2k_spec()
        spec["context"] = {"cp2k_builder": _StubCP2KBuilder()}
        with mock.patch(
            "pipeline_contracts.input_backends.cp2k.validate_cp2k_deck_syntax",
            return_value={"status": "PASS", "errors": []},
        ), mock.patch(
            "pipeline_contracts.input_backends.cp2k.refine_cp2k_generated_input",
            side_effect=lambda text, **_kwargs: {
                "draft": text,
                "status": "PASS",
                "cp2k_advisor_receipt": {"status": "PASS"},
                "resources": {"nprocs": 1},
            },
        ):
            result = direct_build_input("cp2k", self.structure, spec, self.root / "cp2k-out")
        self.assertEqual(result["status"], "PASS")
        deck = Path(result["input_path"]).read_text(encoding="utf-8")
        self.assertIn("&SCCS", deck)
        self.assertIn("&SCCS .TRUE.", deck)
        self.assertIn("&FIXED_ATOMS", deck)
        self.assertIn("LIST 1", deck)
        self.assertIn("&RESTART_HISTORY ON", deck)
        receipt = json.loads(Path(result["receipt_path"]).read_text(encoding="utf-8"))
        self.assertEqual(receipt["engine"], "cp2k")
        self.assertEqual(receipt["source_structure_sha256"], hashlib.sha256(self.structure.read_bytes()).hexdigest())
        self.assertEqual(receipt["input_file"]["sha256"], hashlib.sha256(Path(result["input_path"]).read_bytes()).hexdigest())

    def test_direct_build_and_check_orca(self):
        output = self.root / "orca-out"
        result = direct_build_input("orca", self.structure, self._orca_spec(), output)
        self.assertEqual(result["status"], "PASS")
        checked = direct_check_input(
            "orca", result["input_path"],
            context={"method": self._orca_spec()["method"]},
        )
        self.assertEqual(checked["status"], "PASS")
        receipt = json.loads(Path(result["receipt_path"]).read_text(encoding="utf-8"))
        self.assertEqual(receipt["engine"], "orca")
        self.assertEqual(receipt["version_dialect"], "orca_6")
        # A caller selecting CP2K for an ORCA deck must fail through the CP2K
        # parser; direct mode never probes/chooses another engine implicitly.
        wrong_engine = direct_check_input(
            "cp2k", result["input_path"], context={"cp2k_version": "2025.2"},
        )
        self.assertEqual(wrong_engine["engine"], "cp2k")
        self.assertNotEqual(wrong_engine["status"], "PASS")

    def test_direct_build_and_check_lammps(self):
        spec = self._lammps_spec()
        output = self.root / "lammps-out"
        result = direct_build_input("lammps", self.structure, spec, output)
        self.assertEqual(result["status"], "PASS")
        checked = direct_check_input(
            "lammps", result["input_path"],
            context={
                "operation": "lammps.minimize",
                "target_lammps_version": "22 Jul 2025",
                "runtime_packages": ["MANYBODY"],
            },
        )
        self.assertEqual(checked["status"], "PASS")
        receipt = json.loads(Path(result["receipt_path"]).read_text(encoding="utf-8"))
        self.assertEqual(receipt["engine"], "lammps")
        self.assertTrue(any(row["name"] == "structure.data" for row in receipt["sidecar_artifacts"]))

    def test_engine_selection_is_explicit_and_plugin_listing_needs_no_project(self):
        with self.assertRaises(ValueError):
            direct_build_input("unknown-engine", self.structure, {}, self.root / "out")
        with self.assertRaises(ValueError):
            direct_check_input("unknown-engine", self.structure, context={})
        listing = direct_list_plugins()
        self.assertEqual(listing["status"], "PASS")
        self.assertGreater(listing["count"], 0)
        self.assertTrue(all(row["execution_status"] == "AVAILABLE" for row in listing["plugins"]))
        self.assertTrue(any(row["supported_formats"] for row in listing["plugins"]))
        self.assertTrue(any(row["supported_calculation_operations"] for row in listing["plugins"]))

    def test_cli_direct_build_check_for_all_three_engines_without_docx_project(self):
        from pipeline_contracts.cli import main

        cases = [
            ("cp2k", self._cp2k_spec(), "cp2k-out"),
            ("orca", self._orca_spec(), "orca-out"),
            ("lammps", self._lammps_spec(), "lammps-out"),
        ]
        for engine, spec, output_name in cases:
            with self.subTest(engine=engine):
                spec_path = self.root / f"{engine}.json"
                spec_path.write_text(json.dumps(spec), encoding="utf-8")
                out = io.StringIO()
                patchers = []
                if engine == "cp2k":
                    patchers = [
                        mock.patch(
                            "pipeline_contracts.integrations.chem_scitoolkit.build_chem_scitoolkit_integration",
                            return_value={"builder_class": _StubCP2KBuilder},
                        ),
                        mock.patch(
                            "pipeline_contracts.input_backends.cp2k.validate_cp2k_deck_syntax",
                            return_value={"status": "PASS", "errors": []},
                        ),
                        mock.patch(
                            "pipeline_contracts.input_backends.cp2k.refine_cp2k_generated_input",
                            side_effect=lambda text, **_kwargs: {
                                "draft": text, "status": "PASS",
                                "cp2k_advisor_receipt": {"status": "PASS"},
                                "resources": {"nprocs": 1},
                            },
                        ),
                    ]
                with contextlib.ExitStack() as stack:
                    for patcher in patchers:
                        stack.enter_context(patcher)
                    with contextlib.redirect_stdout(out):
                        code = main([
                            "direct", "build-input",
                            "--engine", engine,
                            "--structure", str(self.structure),
                            "--spec", str(spec_path),
                            "--output-dir", str(self.root / output_name),
                        ])
                self.assertEqual(code, 0, out.getvalue())
                build_result = json.loads(out.getvalue())
                self.assertEqual(build_result["engine"], engine)
                self.assertTrue(Path(build_result["receipt_path"]).is_file())

                check_spec = dict(spec)
                if engine == "lammps":
                    check_spec["context"] = {
                        "operation": "lammps.minimize",
                        "target_lammps_version": "22 Jul 2025",
                        "runtime_packages": ["MANYBODY"],
                    }
                elif engine == "orca":
                    check_spec["context"] = {"method": spec["method"]}
                else:
                    check_spec["context"] = {"cp2k_version": "2025.2"}
                check_path = self.root / f"{engine}-check.json"
                check_path.write_text(json.dumps(check_spec), encoding="utf-8")
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = main([
                        "direct", "check-input", "--engine", engine,
                        "--input", build_result["input_path"],
                        "--spec", str(check_path),
                    ])
                self.assertEqual(code, 0, out.getvalue())
                self.assertEqual(json.loads(out.getvalue())["status"], "PASS")

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["direct", "list-plugins"]), 0)
        self.assertEqual(json.loads(out.getvalue())["status"], "PASS")


if __name__ == "__main__":
    unittest.main()
