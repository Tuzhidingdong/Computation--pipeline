"""Synthetic Ni-Co Builder used to prove capability-neutral dispatch."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping


def build_synthetic_mixed_pair(*, recipe: Mapping[str, Any], output_path: str | Path) -> dict[str, Any]:
    """Write a deterministic two-atom Ni-Co structure; this is not a scientific model."""
    from ase import Atoms
    from ase.io import write

    step = next(
        item for item in recipe.get("construction_steps", [])
        if isinstance(item, Mapping) and item.get("builder_capability_ref", {}).get("plugin_id") == "synthetic_mixed_pair_builder"
    )
    parameters = step["parameters"]
    distance = float(parameters["bond_distance_angstrom"])
    atoms = Atoms(
        symbols=["Ni", "Co"],
        positions=[[0.0, 0.0, 0.0], [distance, 0.0, 0.0]],
        cell=[max(distance + 8.0, 10.0), 10.0, 10.0],
        pbc=False,
    )
    # Emulate the generic Builder's exact-byte provenance contract so the
    # independent read-back validator can audit this synthetic dispatch too.
    atoms.info["pipeline_finite_cluster_build"] = json.dumps({
        "shape": parameters.get("geometry_type"),
        "composition": {"Ni": 1, "Co": 1},
        "owner_construction_decision": recipe.get("owner_construction_decision"),
        "model_recipe_sha256": recipe.get("model_recipe_sha256"),
        "construction_parameters_sha256": hashlib.sha256(json.dumps(
            recipe["construction_parameters"], ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest(),
        "construction_parameter_sources_sha256": hashlib.sha256(json.dumps(
            recipe["construction_parameter_sources"], ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest(),
        "construction_parameter_sources": recipe["construction_parameter_sources"],
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    target = Path(output_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError("synthetic Builder never overwrites output")
    write(str(target), atoms, format="extxyz")
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    return {
        "plugin": "synthetic_mixed_pair_builder",
        "status": "STRUCTURE_BUILT_FOR_REVIEW",
        "output_record": {
            "path": target.as_posix(),
            "sha256": digest,
            "size_bytes": target.stat().st_size,
            "format_id": "extxyz",
            "media_type": "chemical/x-extxyz",
            "role": "builder_structure",
        },
        "provenance": {
            "builder_operation_id": "build_synthetic_mixed_pair",
            "output_sha256": digest,
            "scientific_approval": False,
            "data_classification": "SYNTHETIC",
        },
        "validation": {"status": "PENDING_INDEPENDENT_VALIDATOR"},
    }


def build_synthetic_corrupting_pair(*, recipe: Mapping[str, Any], output_path: str | Path) -> dict[str, Any]:
    """Write valid bytes but lie about their SHA to prove the runtime rejects corruption."""
    result = build_synthetic_mixed_pair(recipe=recipe, output_path=output_path)
    result["output_record"]["sha256"] = "0" * 64
    result["provenance"]["output_sha256"] = "0" * 64
    return result
