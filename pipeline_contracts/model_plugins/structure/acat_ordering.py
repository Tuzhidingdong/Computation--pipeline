"""Optional ACAT adapter for symmetry-aware ordering of an existing ASE cluster.

ACAT is used only for chemical occupancy enumeration. It does not build or
relax the seed geometry, infer chemistry, choose an alloy composition, or
approve a candidate.
"""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
import hashlib
import importlib
import importlib.metadata
import importlib.util
import json
import math
from pathlib import Path
import tempfile
from typing import Any, Mapping

ACAT_VERSION = "2.0.3"
ALLOWED_SYMMETRIES = {
    "spherical",
    "cylindrical",
    "planar",
    "mirror_planar",
    "circular",
    "mirror_circular",
}
MAX_CANDIDATES = 500
MAX_GROUPS = 30
MAX_ENUMERATION_ASSIGNMENTS = 100_000


def _iter_trajectory_frames(path: Path):
    """Yield independent ASE Atoms snapshots without materializing the full trajectory."""
    from ase.io import Trajectory

    with Trajectory(str(path), mode="r") as trajectory:
        for index in range(len(trajectory)):
            yield index + 1, trajectory[index]


def acat_runtime_status() -> dict[str, Any]:
    """Return an evidence-based optional-dependency/API compatibility status."""
    for module_name in ("ase", "networkx", "numpy", "acat"):
        try:
            if importlib.util.find_spec(module_name) is None:
                return {"available": False, "reason": f"optional dependency {module_name!r} is not installed"}
        except (ImportError, ValueError) as exc:
            return {"available": False, "reason": f"cannot resolve optional dependency {module_name!r}: {exc}"}

    try:
        acat_version = importlib.metadata.version("acat")
        if acat_version != ACAT_VERSION:
            return {
                "available": False,
                "reason": f"ACAT {ACAT_VERSION} is required by this adapter; found {acat_version}",
                "acat_version": acat_version,
            }
        import numpy as np
        # ACAT 2.0.3 uses the legacy np.NINF alias. NumPy 2 removed that name,
        # although the required negative-infinity value is unchanged. Restore
        # only this missing constant before importing ACAT; do not downgrade
        # the process-wide NumPy and break unrelated Pipeline dependencies.
        numpy_ninf_compatibility = not hasattr(np, "NINF")
        if numpy_ninf_compatibility:
            setattr(np, "NINF", -np.inf)
        module = importlib.import_module("acat.build.ordering")
        generator = getattr(module, "SymmetricClusterOrderingGenerator", None)
        if generator is None or not callable(generator):
            return {"available": False, "reason": "ACAT public SymmetricClusterOrderingGenerator API is unavailable"}
        run = getattr(generator, "run", None)
        if run is None or not callable(run):
            return {"available": False, "reason": "ACAT SymmetricClusterOrderingGenerator.run API is unavailable"}
        return {
            "available": True,
            "acat_version": acat_version,
            "ase_version": importlib.metadata.version("ase"),
            "networkx_version": importlib.metadata.version("networkx"),
            "numpy_version": importlib.metadata.version("numpy"),
            "numpy_ninf_compatibility_shim": numpy_ninf_compatibility,
            "generator_class": "acat.build.ordering.SymmetricClusterOrderingGenerator",
        }
    except Exception as exc:
        return {
            "available": False,
            "reason": f"ACAT runtime/API compatibility check failed: {type(exc).__name__}: {exc}",
        }


def _problem(message: str) -> dict[str, Any]:
    return {
        "schema_version": "1.0.0",
        "plugin": "acat_multi_element_cluster_ordering",
        "status": "NEEDS_DECISION",
        "decision_required": [message],
        "candidates": [],
        "artifacts": [],
    }


def _positive_integer_map(value: Any) -> dict[str, int] | None:
    if not isinstance(value, Mapping) or not value:
        return None
    result: dict[str, int] = {}
    for symbol, count in value.items():
        if (
            not isinstance(symbol, str)
            or not symbol.strip()
            or isinstance(count, bool)
            or not isinstance(count, int)
            or count < 1
        ):
            return None
        result[symbol.strip()] = count
    if len(result) != len(value):
        return None
    return result


def _count_group_assignments(group_sizes: list[int], totals: tuple[int, ...], limit: int) -> int:
    """Count exact assignments of whole ACAT symmetry groups, stopping at limit."""
    @lru_cache(maxsize=None)
    def count(index: int, remaining: tuple[int, ...]) -> int:
        if index == len(group_sizes):
            return int(all(item == 0 for item in remaining))
        size = group_sizes[index]
        total = 0
        for element_index, available in enumerate(remaining):
            if available < size:
                continue
            next_remaining = list(remaining)
            next_remaining[element_index] -= size
            total += count(index + 1, tuple(next_remaining))
            if total > limit:
                return limit + 1
        return total

    return count(0, totals)


def build_multielement_cluster_orderings(
    arguments: Mapping[str, Any],
    *,
    output_dir: str | Path,
) -> dict[str, Any]:
    """Run ACAT's real systematic symmetric ordering API on eligible seed sites.

    The input is an existing hash-pinned ASE Atoms artifact. Sites outside
    eligible_site_indices are never passed to ACAT and retain their identities.
    The adapter currently supports bounded deterministic systematic search only.
    """
    plugin = "acat_multi_element_cluster_ordering"
    if not isinstance(arguments, Mapping):
        return _problem("ACAT arguments must be a Mapping")
    values = dict(arguments)
    allowed_arguments = {
        "seed_template", "composition", "eligible_site_indices",
        "symmetry", "cutoff", "run_mode", "max_candidates",
    }
    unknown_arguments = sorted(set(values) - allowed_arguments)
    if unknown_arguments:
        return _problem(f"unsupported ACAT ordering parameters: {unknown_arguments}")

    runtime = acat_runtime_status()
    if not runtime.get("available"):
        return {
            "schema_version": "1.0.0",
            "plugin": plugin,
            "status": "TOOL_UNAVAILABLE",
            "reason": runtime.get("reason") or "ACAT is not available",
            "candidates": [],
            "artifacts": [],
            "provenance": {"runtime_check": runtime},
        }

    seed = values.get("seed_template")
    if not isinstance(seed, Mapping):
        return _problem("seed_template must identify an existing ASE structure by path, SHA-256, Artifact ID and Artifact SHA-256")
    required_identity = ("path", "sha256", "artifact_id", "artifact_sha256")
    if any(not isinstance(seed.get(key), str) or not seed.get(key).strip() for key in required_identity):
        return _problem("seed_template requires non-empty path, sha256, artifact_id and artifact_sha256")
    if not isinstance(seed.get("sha256"), str) or len(seed["sha256"]) != 64:
        return _problem("seed_template.sha256 must be a 64-character SHA-256")
    if seed.get("sha256", "").lower() != seed.get("artifact_sha256", "").lower():
        return _problem("seed_template artifact identity SHA must exactly match its source SHA")

    target_composition = _positive_integer_map(values.get("composition"))
    if target_composition is None or len(target_composition) < 2:
        return _problem("composition must be an exact positive-integer multi-element element/count map")
    indices = values.get("eligible_site_indices")
    if (
        not isinstance(indices, list)
        or not indices
        or any(isinstance(item, bool) or not isinstance(item, int) for item in indices)
        or len(set(indices)) != len(indices)
    ):
        return _problem("eligible_site_indices must be a non-empty list of unique integer atom indices")
    if values.get("run_mode") != "systematic":
        return _problem("only run_mode='systematic' is currently supported; stochastic sampling is not enabled")
    symmetry = values.get("symmetry")
    if not isinstance(symmetry, str) or symmetry not in ALLOWED_SYMMETRIES:
        return _problem(f"symmetry must be one of the supported ASAP3-free modes: {sorted(ALLOWED_SYMMETRIES)}")
    cutoff = values.get("cutoff")
    if isinstance(cutoff, bool) or not isinstance(cutoff, (int, float)) or not math.isfinite(float(cutoff)) or not (0 < float(cutoff) <= 10.0):
        return _problem("cutoff must be an explicit finite value in (0, 10] Angstrom")
    max_candidates = values.get("max_candidates")
    if (
        isinstance(max_candidates, bool)
        or not isinstance(max_candidates, int)
        or not (1 <= max_candidates <= MAX_CANDIDATES)
    ):
        return _problem(f"max_candidates must be an integer between 1 and {MAX_CANDIDATES}")

    try:
        from ase.data import atomic_numbers
        import numpy as np
        from pipeline_contracts.model_plugins.structure.core import (
            ase_structure_mapping,
            read_ase_source,
        )

        if any(symbol not in atomic_numbers or atomic_numbers[symbol] <= 0 for symbol in target_composition):
            return _problem("composition contains an unknown ASE chemical element symbol")
        seed_atoms, source_record = read_ase_source(seed, "seed_template")
    except Exception as exc:
        return _problem(f"seed_template could not be verified/read by ASE: {type(exc).__name__}: {exc}")

    if not seed_atoms or not all(math.isfinite(float(x)) for x in seed_atoms.positions.flatten()):
        return _problem("seed_template must contain atoms with finite Cartesian coordinates")
    if any(index < 0 or index >= len(seed_atoms) for index in indices):
        return _problem("eligible_site_indices contains an index outside the seed template")
    if sum(target_composition.values()) != len(seed_atoms):
        return _problem("composition atom counts must sum exactly to the seed-template atom count")

    original_symbols = seed_atoms.get_chemical_symbols()
    fixed_indices = [index for index in range(len(seed_atoms)) if index not in set(indices)]
    fixed_counts = Counter(original_symbols[index] for index in fixed_indices)
    eligible_counts: dict[str, int] = {}
    for symbol, total in target_composition.items():
        remaining = total - fixed_counts.get(symbol, 0)
        if remaining < 0:
            return _problem(f"target composition for {symbol} is smaller than the fixed non-eligible seed-site count")
        if remaining > 0:
            eligible_counts[symbol] = remaining
    if sum(eligible_counts.values()) != len(indices):
        return _problem("target composition is incompatible with fixed non-eligible sites and eligible-site count")
    if len(eligible_counts) < 2:
        return _problem("eligible sites must admit at least two elements; no multi-element ordering would be generated")

    # Preserve source atom identity if present; otherwise establish a stable,
    # explicit identity from the verified template SHA and original atom index.
    if "atom_id" in seed_atoms.arrays:
        atom_ids = [
            item.decode("utf-8") if isinstance(item, bytes) else str(item)
            for item in seed_atoms.arrays["atom_id"]
        ]
        if len(atom_ids) != len(seed_atoms) or any(not item for item in atom_ids) or len(set(atom_ids)) != len(atom_ids):
            return _problem("seed_template atom_id array is missing, blank or non-unique")
        atom_id_origin = "preserved_from_verified_seed_template"
    else:
        atom_ids = [f"seed:{seed['sha256'].lower()[:16]}:atom:{index:06d}" for index in range(len(seed_atoms))]
        atom_id_origin = "stable_identity_from_verified_template_sha_and_original_index"

    eligible = seed_atoms[indices]
    # ACAT only needs element identities and coordinates. Keep string atom IDs
    # out of its temporary .traj frames; restore them on the full candidate by
    # original seed index after ACAT returns each ordering.
    if "atom_id" in eligible.arrays:
        del eligible.arrays["atom_id"]
    elements = sorted(eligible_counts)
    ratios = {symbol: eligible_counts[symbol] / len(indices) for symbol in elements}
    work_dir = Path(tempfile.mkdtemp(prefix="pipeline-acat-ordering-"))
    trajectory_path = work_dir / "orderings.traj"
    try:
        module = importlib.import_module("acat.build.ordering")
        generator_class = module.SymmetricClusterOrderingGenerator
        generator = generator_class(
            eligible,
            elements=elements,
            symmetry=symmetry,
            cutoff=float(cutoff),
            composition=ratios,
            trajectory=str(trajectory_path),
            append_trajectory=False,
        )
        groups = getattr(generator, "groups", None)
        if not isinstance(groups, list) or not groups:
            return _problem("ACAT returned no symmetry-equivalent site groups")
        flattened = [index for group in groups for index in group]
        if sorted(flattened) != list(range(len(indices))) or len(flattened) != len(set(flattened)):
            return _problem("ACAT symmetry groups do not form a complete, unique partition of eligible sites")
        if len(groups) > MAX_GROUPS:
            return _problem(
                f"ACAT systematic search is limited to {MAX_GROUPS} symmetry groups; refusing ACAT's automatic stochastic fallback"
            )
        totals = tuple(eligible_counts[symbol] for symbol in elements)
        assignment_count = _count_group_assignments([len(group) for group in groups], totals, MAX_ENUMERATION_ASSIGNMENTS)
        if assignment_count == 0:
            return _problem("no exact integer composition can be assigned using the selected indivisible ACAT symmetry groups")
        if assignment_count > MAX_ENUMERATION_ASSIGNMENTS:
            return _problem(
                f"systematic search would examine more than {MAX_ENUMERATION_ASSIGNMENTS} group assignments; reduce eligible sites or refine explicit symmetry"
            )

        # ACAT 2.0.3's run(unique=True) stores repeated references to one
        # mutable Atoms object in its internal de-duplication list. That makes
        # later candidates compare against the same mutated object and vanish.
        # Enumerate every bounded systematic assignment, then apply ACAT's own
        # WL graph comparator to independent trajectory snapshots here.
        generator.run(max_gen=assignment_count, mode="systematic", unique=False, verbose=False)
        if not trajectory_path.is_file():
            return _problem("ACAT completed without writing an ordering trajectory")

        from acat.ga.graph_comparators import WLGraphComparator
        comparator = WLGraphComparator()
        candidates = []
        signatures = set()
        accepted_frames = []
        frames = _iter_trajectory_frames(trajectory_path)
        frames_seen = 0
        for frame_index, frame in frames:
            frames_seen = frame_index
            if len(frame) != len(indices):
                return _problem("ACAT candidate atom count differs from the eligible-site template")
            if frame.get_chemical_symbols() == eligible.get_chemical_symbols():
                # A chemically unchanged template is still a valid ordering only
                # when the target composition itself requests that assignment.
                pass
            expected_positions = eligible.get_positions()
            if not (abs(frame.get_positions() - expected_positions) <= 1e-8).all():
                return _problem("ACAT changed seed-template coordinates; this adapter permits chemical ordering only")
            if not np.array_equal(frame.cell.array, eligible.cell.array) or frame.pbc.tolist() != eligible.pbc.tolist():
                return _problem("ACAT changed seed-template cell or periodic boundary conditions")
            frame_symbols = frame.get_chemical_symbols()
            if Counter(frame_symbols) != Counter(eligible_counts):
                return _problem(
                    "ACAT produced a near-composition or otherwise inexact eligible-site composition; candidate rejected"
                )
            signature = tuple(frame_symbols)
            if signature in signatures:
                continue
            if any(comparator.looks_like(frame, previous) for previous in accepted_frames):
                continue
            signatures.add(signature)
            accepted_frames.append(frame.copy())

            full = seed_atoms.copy()
            if "atom_id" not in full.arrays:
                full.new_array("atom_id", np.asarray(atom_ids, dtype=str))
            full_symbols = list(original_symbols)
            for local_index, global_index in enumerate(indices):
                full_symbols[global_index] = frame_symbols[local_index]
            full.set_chemical_symbols(full_symbols)
            if Counter(full_symbols) != Counter(target_composition):
                return _problem("merged full-seed candidate does not match the exact requested total composition")
            if not (abs(full.get_positions() - seed_atoms.get_positions()) <= 1e-12).all():
                return _problem("candidate merge changed seed-template coordinates")
            if not np.array_equal(full.cell.array, seed_atoms.cell.array) or full.pbc.tolist() != seed_atoms.pbc.tolist():
                return _problem("candidate merge changed seed-template cell or PBC")

            ordering = [
                {"seed_atom_index": int(global_index), "atom_id": atom_ids[global_index], "element": frame_symbols[local_index]}
                for local_index, global_index in enumerate(indices)
            ]
            identity_map = [
                {"seed_atom_index": index, "atom_id": atom_ids[index], "element": full_symbols[index]}
                for index in range(len(full_symbols))
            ]
            parameter_record = {
                "symmetry": symmetry,
                "cutoff_angstrom": float(cutoff),
                "eligible_site_indices": [int(index) for index in indices],
                "target_composition": target_composition,
                "eligible_site_composition": eligible_counts,
                "run_mode": "systematic",
                "max_candidates": max_candidates,
            }
            candidate_hash = hashlib.sha256(
                json.dumps({"seed_sha256": source_record["sha256"], "symbols": full_symbols, "parameters": parameter_record},
                           sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            candidate_id = f"acat-ordering-{candidate_hash[:16]}"
            mapping = ase_structure_mapping(
                full,
                structure_type="finite_metal_cluster",
                source={
                    "artifact_id": source_record.get("artifact_id"),
                    "artifact_sha256": source_record.get("artifact_sha256"),
                    "sha256": source_record["sha256"],
                },
                metadata={
                    "ordering_backend": "ACAT",
                    "ordering_candidate_id": candidate_id,
                    "atom_identity_origin": atom_id_origin,
                    "ordering": ordering,
                    "seed_atom_identity_mapping": identity_map,
                },
            )
            candidates.append({
                "candidate_id": candidate_id,
                "structure": mapping,
                "validation": {
                    "status": "PASS",
                    "readback": "PENDING_OUTER_ADAPTER_SERIALIZATION",
                    "atom_count_match": len(full) == len(seed_atoms),
                    "exact_composition_match": dict(sorted(Counter(full_symbols).items())) == dict(sorted(target_composition.items())),
                    "eligible_composition_match": dict(sorted(Counter(frame_symbols).items())) == dict(sorted(eligible_counts.items())),
                    "coordinates_unchanged": True,
                    "cell_unchanged": True,
                    "pbc_unchanged": True,
                    "fixed_site_elements_unchanged": all(full_symbols[index] == original_symbols[index] for index in fixed_indices),
                    "atom_identity_mapping": identity_map,
                    "ordering": ordering,
                    "input_template_artifact_id": source_record.get("artifact_id"),
                    "input_template_sha256": source_record["sha256"],
                },
                "provenance": {
                    "candidate_ordering_sha256": candidate_hash,
                    "generator_class": "acat.build.ordering.SymmetricClusterOrderingGenerator",
                },
            })
            if len(candidates) >= max_candidates:
                break
        if not candidates:
            return _problem("ACAT produced no distinct ordering candidates within the specified bound")

        return {
            "schema_version": "1.0.0",
            "plugin": plugin,
            "status": "CANDIDATES_READY_FOR_REVIEW",
            "candidates": candidates,
            "artifacts": [],
            "validation": {
                "status": "PASS",
                "candidate_count": len(candidates),
                "systematic_assignment_space": assignment_count,
                "symmetry_group_count": len(groups),
                "exact_composition_checked_for_every_candidate": True,
                "seed_geometry_preserved": True,
                "atom_identity_mapping_preserved": True,
            },
            "provenance": {
                "input_template_artifact_id": source_record.get("artifact_id"),
                "input_template_sha256": source_record["sha256"],
                "input_template_path": source_record["path"],
                "target_composition": target_composition,
                "eligible_site_indices": [int(index) for index in indices],
                "eligible_site_composition": eligible_counts,
                "atom_identity_origin": atom_id_origin,
                "acat_version": runtime["acat_version"],
                "ase_version": runtime["ase_version"],
                "networkx_version": runtime["networkx_version"],
                "numpy_version": runtime["numpy_version"],
                "generator_class": runtime["generator_class"],
                "generator_api": "SymmetricClusterOrderingGenerator(atoms, elements, symmetry, cutoff, composition, trajectory, append_trajectory)",
                "parameters": {
                    "symmetry": symmetry,
                    "cutoff_angstrom": float(cutoff),
                    "run_mode": "systematic",
                    "max_candidates": max_candidates,
                    "unique": True,
                    "acat_run_unique_flag": False,
                    "unique_deduplication": "ACAT_WLGraphComparator_on_independent_trajectory_frames",
                    "max_groups": MAX_GROUPS,
                    "max_systematic_assignments": MAX_ENUMERATION_ASSIGNMENTS,
                    "random_seed": None,
                    "randomness": "NOT_USED; deterministic systematic enumeration",
                },
                "symmetry_groups_seed_atom_indices": [
                    [int(indices[local_index]) for local_index in group] for group in groups
                ],
                "systematic_assignment_space": assignment_count,
                "systematic_assignments_generated": assignment_count,
                "candidate_frames_examined_for_unique_bound": frames_seen,
                "asap3_used": False,
                "scientific_boundary": (
                    "Chemical-site ordering only. No seed geometry construction, coordinate relaxation, "
                    "energy ranking, support assembly, topology inference, DFT, or scientific approval."
                ),
            },
        }
    except Exception as exc:
        return {
            "schema_version": "1.0.0",
            "plugin": plugin,
            "status": "FAILED",
            "errors": [f"{type(exc).__name__}: {exc}"],
            "candidates": [],
            "artifacts": [],
            "provenance": {"runtime_check": runtime},
        }
    finally:
        import shutil
        if "frames" in locals():
            close_frames = getattr(frames, "close", None)
            if callable(close_frames):
                close_frames()
        shutil.rmtree(work_dir, ignore_errors=True)
