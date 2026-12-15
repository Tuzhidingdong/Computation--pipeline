from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "tests"))
from test_lammps_backend_and_reporting import _minimize_parameters, _npt_parameters, _nvt_parameters, _prepare


def _potential(path: Path) -> dict:
    return {
        "path": str(path.resolve()),
        "input_name": path.name,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def generate(output_dir: Path, potential_path: Path) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    potential = _potential(potential_path)
    structure_eam = {
        "elements": ["Cu", "Cu"],
        "positions": [[1.0, 1.0, 1.0], [2.0, 2.0, 2.0]],
        "cell": {"bounds": [[0, 12], [0, 12], [0, 12]]},
    }
    paths: list[Path] = []
    for kind, parameters in (
        ("minimize", _minimize_parameters()),
        ("nvt", _nvt_parameters()),
        ("npt", _npt_parameters()),
    ):
        profile = {
            "units": "metal",
            "atom_style": "atomic",
            "boundary": ["p", "p", "p"],
            "atom_masses": {"Cu": 63.546},
            "force_field": {
                "family": "eam",
                "pair_style": "eam/alloy",
                "pair_coeff": [f"* * {potential_path.name} Cu"],
                "required_packages": ["MANYBODY"],
                "files": [potential],
            },
            "ensemble": {"kind": kind, "parameters": parameters},
            "dry_run": True,
        }
        result = _prepare(
            output_dir / kind, profile, f"lammps.{kind}", structure_eam, ["MANYBODY"],
            runtime_version="7 Aug 2019" if kind == "minimize" else "22 Jul 2025",
        )
        input_path = Path(result["input_path"])
        paths.append(input_path)

    molecular_structure = {
        "atoms": [
            {"element": "Ar", "position": [1, 1, 1], "charge": 0.5, "molecule_id": 1},
            {"element": "Ar", "position": [2, 2, 2], "charge": -0.5, "molecule_id": 1},
        ],
        "cell": {"bounds": [[0, 15], [0, 15], [0, 15]]},
    }
    molecular_profile = {
        "units": "real",
        "atom_style": "full",
        "boundary": ["p", "p", "p"],
        "atom_masses": {"Ar": 39.948},
        "force_field": {
            "family": "molecular",
            "pair_style": "lj/cut/coul/long",
            "pair_style_arguments": ["10.0", "10.0"],
            "pair_coeff": ["1 1 0.0103 3.4"],
            "required_packages": ["MOLECULE", "KSPACE"],
            "files": [],
            "kspace_style": "pppm 1.0e-4",
        },
        "ensemble": {"kind": "npt", "parameters": _npt_parameters()},
        "dry_run": True,
    }
    result = _prepare(
        output_dir / "molecular",
        molecular_profile,
        "lammps.npt",
        molecular_structure,
        ["MOLECULE", "KSPACE"],
    )
    input_path = Path(result["input_path"])
    paths.append(input_path)

    # Multi-element, charge-style real-unit regression: type indices must
    # follow the same sorted element mapping as the emitted Masses section.
    multi_structure = {
        "atoms": [
            {"element": "Ne", "position": [2, 2, 2], "charge": -0.5},
            {"element": "Ar", "position": [1, 1, 1], "charge": 0.5},
        ],
        "cell": {"bounds": [[0, 14], [0, 14], [0, 14]]},
    }
    multi_profile = {
        "units": "real",
        "atom_style": "charge",
        "boundary": ["p", "p", "p"],
        "atom_masses": {"Ne": 20.1797, "Ar": 39.948},
        "force_field": {
            "family": "molecular",
            "pair_style": "lj/cut/coul/long",
            "pair_style_arguments": ["10.0", "10.0"],
            "pair_coeff": ["1 1 0.005 3.1", "2 2 0.0103 3.4"],
            "required_packages": ["MOLECULE", "KSPACE"],
            "files": [],
            "kspace_style": "pppm 1.0e-4",
        },
        "ensemble": {"kind": "nvt", "parameters": _nvt_parameters()},
        "dry_run": True,
    }
    multi_result = _prepare(
        output_dir / "multi-element-charge",
        multi_profile,
        "lammps.nvt",
        multi_structure,
        ["MOLECULE", "KSPACE"],
        runtime_version="22 Jul 2025",
    )
    paths.append(Path(multi_result["input_path"]))
    return paths


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--potential-file", required=True, type=Path)
    args = parser.parse_args()
    for item in generate(args.output_dir, args.potential_file):
        print(item)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
