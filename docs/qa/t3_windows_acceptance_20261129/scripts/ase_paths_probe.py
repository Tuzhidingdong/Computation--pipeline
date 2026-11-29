"""Real Windows probe of registered finite-cluster route and four ASE native paths.

SYNTHETIC parameters copied from the repository test fixtures; never CORR scientific input.
"""
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
from ase.io import read

CHECKOUT = Path(sys.argv[1])
OUTROOT = Path(sys.argv[2])
sys.path.insert(0, str(CHECKOUT))

from pipeline_contracts.model_plugins.structure import plugin_routes  # noqa: E402
from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY  # noqa: E402

CASES = {
    "icosahedron": {
        "shape": "icosahedron", "element": "Cu",
        "lattice_constant_angstrom": 3.615, "vacuum_angstrom": 5.0,
        "number_of_shells": 2, "expected_composition": {"Cu": 13},
    },
    "decahedron": {
        "shape": "decahedron", "element": "Cu",
        "lattice_constant_angstrom": 3.615, "vacuum_angstrom": 5.0,
        "p": 2, "q": 1, "r": 0,
    },
    "octahedron": {
        "shape": "octahedron", "element": "Cu",
        "lattice_constant_angstrom": 3.615, "vacuum_angstrom": 5.0,
        "length": 3, "cutoff": 0,
    },
    "wulff": {
        "shape": "wulff", "element": "Cu",
        "lattice_constant_angstrom": 3.615, "vacuum_angstrom": 5.0,
        "surfaces": [[1, 0, 0], [1, 1, 0], [1, 1, 1]],
        "surface_energies_ev_angstrom2": [1.0, 1.2, 1.4],
        "target_atom_count": 13, "lattice_structure": "fcc", "rounding": "closest",
    },
}

report = {
    "classification": "SYNTHETIC_TEST_FIXTURE_NOT_CORR_SCIENCE",
    "checkout": str(CHECKOUT),
    "head": __import__("subprocess").check_output(["git", "-C", str(CHECKOUT), "rev-parse", "HEAD"], text=True).strip(),
    "route": plugin_routes()["finite metal cluster"],
    "cases": {},
}
OUTROOT.mkdir(parents=True, exist_ok=True)

for name, params in CASES.items():
    dest = OUTROOT / name
    dest.mkdir(parents=True, exist_ok=True)
    result = MODEL_PLUGIN_REGISTRY.invoke("build_finite_metal_cluster", params, output_dir=dest)
    path = dest / "ase_finite_metal_cluster.extxyz"
    case = {
        "parameters": params,
        "invoke_status": result.get("status"),
        "builder_api": (result.get("provenance") or {}).get("builder_api"),
        "output_exists": path.is_file(),
    }
    if path.is_file():
        atoms = read(str(path), format="extxyz")
        symbols = atoms.get_chemical_symbols()
        composition = {s: symbols.count(s) for s in sorted(set(symbols))}
        positions = atoms.get_positions()
        declared = np.asarray((result.get("structure") or {}).get("positions_angstrom", []), dtype=float)
        delta = float(np.max(np.abs(positions - declared))) if declared.size else None
        case.update({
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "size_bytes": path.stat().st_size,
            "atom_count": len(atoms),
            "composition": composition,
            "pbc": atoms.pbc.tolist(),
            "finite_coordinates": bool(np.isfinite(positions).all()),
            "readback_max_coordinate_delta_angstrom": delta,
            "builder_reported_sha256": (result.get("provenance") or {}).get("output_sha256"),
            "builder_reported_atom_count": (result.get("provenance") or {}).get("atom_count"),
            "builder_reported_composition": (result.get("provenance") or {}).get("composition"),
            "builder_validation": result.get("validation"),
        })
    report["cases"][name] = case

out = OUTROOT / "ase_paths_probe.json"
out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(json.dumps({
    "head": report["head"],
    "route_status": report["route"]["status"],
    "cases": {k: {kk: v.get(kk) for kk in ("invoke_status", "atom_count", "composition", "pbc", "sha256", "readback_max_coordinate_delta_angstrom")} for k, v in report["cases"].items()},
}, indent=2))
