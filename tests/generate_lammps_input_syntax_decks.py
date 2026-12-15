from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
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
                "pair_style": "eam",
                "pair_coeff": [f"* * {potential_path.name}"],
                "required_packages": ["MANYBODY"],
                "files": [potential],
            },
            "ensemble": {"kind": kind, "parameters": parameters},
            "dry_run": True,
        }
        result = _prepare(
            output_dir / kind, profile, f"lammps.{kind}", structure_eam, ["MANYBODY"]
        )
        input_path = Path(result["input_path"])
        input_path.rename(output_dir / f"eam-{kind}.in")
        for artifact in result.get("generated_artifacts", []):
            source = Path(artifact["path"])
            if source.exists() and source.name == potential_path.name:
                source.rename(output_dir / source.name)
        paths.append(output_dir / f"eam-{kind}.in")

    molecular_structure = {
        "atoms": [
            {"element": "Ar", "position": [1, 1, 1], "charge": 0.0, "molecule_id": 1},
            {"element": "Ar", "position": [2, 2, 2], "charge": 0.0, "molecule_id": 1},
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
    input_path.rename(output_dir / "molecular-kspace-npt.in")
    paths.append(output_dir / "molecular-kspace-npt.in")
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
