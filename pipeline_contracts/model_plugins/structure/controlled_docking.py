"""Controlled rigid docking and topology-preserving optional MLIP pre-relaxation.

The module is dependency-light: rigid docking and topology checks operate on
JSON-compatible StructureMapping objects with NumPy only. ASE and MACE are
loaded lazily by the optional relaxation adapter. No candidate is scientifically
approved or registered as a production Artifact by these operations.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from pipeline_contracts.interatomic_distance import (
    DEFAULT_MIN_INTERATOMIC_DISTANCE_ANGSTROM,
    minimum_interatomic_distance_report,
    format_interatomic_distance_violations,
    covalent_radii_for_species,
)

SCHEMA_VERSION = "1.0.0"
DOCK_OPERATION_ID = "dock_finite_cluster_on_support"
RELAX_OPERATION_ID = "pre_relax_and_filter_candidates"


class ControlledDockingError(ValueError):
    """A docking, metadata, topology, or selection contract is invalid."""


class OptionalCalculatorUnavailable(RuntimeError):
    """An optional ASE/MACE calculator dependency is not installed."""


def _canonical_sha256(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _finite_number(value: Any, label: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ControlledDockingError(f"{label} must be a finite number")
    result = float(value)
    if not math.isfinite(result) or (positive and result <= 0):
        qualifier = "positive and finite" if positive else "finite"
        raise ControlledDockingError(f"{label} must be {qualifier}")
    return result


def _structure_mapping(value: Any, label: str) -> dict[str, Any]:
    """Normalize an ASE Atoms-like object or a StructureMapping without importing ASE."""
    if isinstance(value, Mapping):
        result = deepcopy(dict(value))
    elif all(hasattr(value, name) for name in ("get_chemical_symbols", "get_positions", "arrays")):
        result = {
            "schema_version": SCHEMA_VERSION,
            "backend": "ase",
            "structure_type": "atomic_structure",
            "atom_count": len(value),
            "species": list(value.get_chemical_symbols()),
            "positions_angstrom": np.asarray(value.get_positions(), dtype=float).tolist(),
            "cell_angstrom": np.asarray(getattr(value, "cell", np.zeros((3, 3))), dtype=float).tolist(),
            "periodic_boundary_conditions": np.asarray(getattr(value, "pbc", [False] * 3), dtype=bool).tolist(),
            "arrays": {str(k): np.asarray(v).tolist() for k, v in value.arrays.items() if k not in {"numbers", "positions"}},
        }
    else:
        raise ControlledDockingError(f"{label} must be a StructureMapping or ASE Atoms object")

    species = result.get("species")
    positions = result.get("positions_angstrom")
    if not isinstance(species, list) or not species:
        raise ControlledDockingError(f"{label}.species must be a non-empty list")
    if any(not isinstance(item, str) or not item.strip() for item in species):
        raise ControlledDockingError(f"{label}.species entries must be non-empty strings")
    coordinates = np.asarray(positions, dtype=float)
    if coordinates.shape != (len(species), 3) or not np.isfinite(coordinates).all():
        raise ControlledDockingError(f"{label}.positions_angstrom must be a finite N x 3 array")
    arrays = result.get("arrays", {})
    if not isinstance(arrays, Mapping):
        raise ControlledDockingError(f"{label}.arrays must be an object")
    result["arrays"] = {str(k): deepcopy(v) for k, v in arrays.items()}
    result["positions_angstrom"] = coordinates.tolist()
    result["atom_count"] = len(species)
    return result


def _string_array(structure: Mapping[str, Any], name: str, *, required: bool = False) -> list[str] | None:
    values = structure.get("arrays", {}).get(name)
    if values is None:
        if required:
            raise ControlledDockingError(f"structure requires an explicit arrays.{name} mapping")
        return None
    if not isinstance(values, list) or len(values) != len(structure["species"]):
        raise ControlledDockingError(f"arrays.{name} must map every structure atom")
    normalized = [str(item) for item in values]
    if any(not item.strip() for item in normalized):
        raise ControlledDockingError(f"arrays.{name} values must be non-empty")
    return normalized


def _random_rotation(rng: np.random.Generator) -> np.ndarray:
    """Uniform random proper rotation generated from a unit quaternion."""
    u1, u2, u3 = rng.random(3)
    q = np.asarray([
        math.sqrt(1 - u1) * math.sin(2 * math.pi * u2),
        math.sqrt(1 - u1) * math.cos(2 * math.pi * u2),
        math.sqrt(u1) * math.sin(2 * math.pi * u3),
        math.sqrt(u1) * math.cos(2 * math.pi * u3),
    ])
    x, y, z, w = q
    return np.asarray([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ])


def _aligned_rmsd(left_positions: Any, right_positions: Any) -> float:
    left = np.asarray(left_positions, dtype=float)
    right = np.asarray(right_positions, dtype=float)
    if left.shape != right.shape or left.ndim != 2 or left.shape[1] != 3:
        raise ControlledDockingError("RMSD requires matching N x 3 coordinate arrays")
    left_zero = left - left.mean(axis=0)
    right_zero = right - right.mean(axis=0)
    u, _, vt = np.linalg.svd(left_zero.T @ right_zero)
    correction = np.eye(3)
    correction[2, 2] = 1.0 if np.linalg.det(u @ vt) >= 0 else -1.0
    rotation = u @ correction @ vt
    delta = left_zero @ rotation - right_zero
    return float(np.sqrt(np.mean(np.sum(delta * delta, axis=1))))


def _selector_matches(selector: str, structure: Mapping[str, Any], index: int, role: str) -> bool:
    """Resolve role, element, fragment_id, or arbitrary per-atom array selectors."""
    species = structure["species"][index]
    arrays = structure.get("arrays", {})
    fragment_ids = arrays.get("fragment_id", [])
    roles = arrays.get("role", [])
    raw = str(selector).strip()
    if ":" in raw:
        field, expected = raw.split(":", 1)
    elif "=" in raw:
        field, expected = raw.split("=", 1)
    else:
        field, expected = "any", raw
    if field == "role":
        return role == expected
    if field in {"element", "species"}:
        return species == expected
    if field == "fragment_id":
        return index < len(fragment_ids) and str(fragment_ids[index]) == expected
    if field == "any":
        return expected in {species, role, str(fragment_ids[index]) if index < len(fragment_ids) else ""}
    if field in arrays and isinstance(arrays[field], list) and len(arrays[field]) > index:
        return str(arrays[field][index]) == expected
    raise ControlledDockingError(f"unsupported atom-pair selector {selector!r}")


def _pair_constraints_pass(
    support: Mapping[str, Any],
    cluster: Mapping[str, Any],
    support_positions: np.ndarray,
    cluster_positions: np.ndarray,
    rules: Sequence[Mapping[str, Any]],
    minimum_interfragment_distance_angstrom: float | None,
    covalent_scale: float = 0.65,
) -> tuple[bool, list[dict[str, Any]]]:
    distances = np.linalg.norm(support_positions[:, None, :] - cluster_positions[None, :, :], axis=2)
    violations: list[dict[str, Any]] = []
    support_ids = support["arrays"]["atom_id"]
    cluster_ids = cluster["arrays"]["atom_id"]
    support_radii = covalent_radii_for_species(support["species"])
    cluster_radii = covalent_radii_for_species(cluster["species"])
    thresholds = float(covalent_scale) * (
        support_radii[:, None] + cluster_radii[None, :]
    )
    constraint_names = np.full(thresholds.shape, "covalent_radius_contact", dtype=object)
    if minimum_interfragment_distance_angstrom is not None:
        fixed = float(minimum_interfragment_distance_angstrom)
        use_fixed = fixed > thresholds
        thresholds = np.maximum(thresholds, fixed)
        constraint_names[use_fixed] = "minimum_interfragment_distance_angstrom"
    for i, j in zip(*np.where(distances < thresholds)):
        violations.append({
            "constraint": str(constraint_names[int(i), int(j)]),
            "atom_a_id": support_ids[int(i)], "atom_b_id": cluster_ids[int(j)],
            "elements": [support["species"][int(i)], cluster["species"][int(j)]],
            "distance_angstrom": float(distances[i, j]),
            "minimum_angstrom": float(thresholds[i, j]),
        })
    for rule_index, rule in enumerate(rules):
        if not isinstance(rule, Mapping):
            raise ControlledDockingError(f"forbidden_pair_min_distance[{rule_index}] must be an object")
        group_a = rule.get("group_a")
        group_b = rule.get("group_b")
        minimum = _finite_number(rule.get("min_angstrom"), f"forbidden_pair_min_distance[{rule_index}].min_angstrom", positive=True)
        if not isinstance(group_a, str) or not group_a.strip() or not isinstance(group_b, str) or not group_b.strip():
            raise ControlledDockingError(f"forbidden_pair_min_distance[{rule_index}] requires non-empty group_a/group_b selectors")
        for i in range(len(support["species"])):
            for j in range(len(cluster["species"])):
                direct = _selector_matches(group_a, support, i, "support") and _selector_matches(group_b, cluster, j, "cluster")
                reverse = _selector_matches(group_b, support, i, "support") and _selector_matches(group_a, cluster, j, "cluster")
                if (direct or reverse) and distances[i, j] < minimum:
                    violations.append({
                        "constraint": f"forbidden_pair_min_distance[{rule_index}]",
                        "group_a": group_a, "group_b": group_b,
                        "atom_a_id": support_ids[i], "atom_b_id": cluster_ids[j],
                        "distance_angstrom": float(distances[i, j]), "minimum_angstrom": minimum,
                    })
    return not violations, violations


def _repair_mild_covalent_contacts(
    support: Mapping[str, Any],
    cluster: Mapping[str, Any],
    support_positions: np.ndarray,
    placed_positions: np.ndarray,
    minimum_interfragment_distance_angstrom: float | None,
    covalent_scale: float,
    *,
    maximum_total_translation_angstrom: float = 0.6,
) -> tuple[np.ndarray, float]:
    """Translate a rigid docked fragment away from mild covalent-radius clashes."""
    support_radii = covalent_radii_for_species(support["species"])
    cluster_radii = covalent_radii_for_species(cluster["species"])
    thresholds = float(covalent_scale) * (
        support_radii[:, None] + cluster_radii[None, :]
    )
    if minimum_interfragment_distance_angstrom is not None:
        thresholds = np.maximum(thresholds, float(minimum_interfragment_distance_angstrom))
    adjusted = np.asarray(placed_positions, dtype=float).copy()
    total_translation = np.zeros(3, dtype=float)
    for _ in range(20):
        delta = adjusted[None, :, :] - support_positions[:, None, :]
        distances = np.linalg.norm(delta, axis=2)
        overlap = thresholds - distances
        pairs = np.argwhere(overlap > 1.0e-8)
        if not len(pairs):
            break
        maximum_penetration = float(max(overlap[i, j] for i, j in pairs))
        # Large clashes are not repaired by arbitrary rigid translations; let
        # the sampler reject them and try a different orientation instead.
        if maximum_penetration > 0.55:
            return np.asarray(placed_positions, dtype=float), 0.0
        vector = np.zeros(3, dtype=float)
        weights = 0.0
        deepest_direction = None
        deepest_penetration = -1.0
        for i, j in pairs:
            penetration = float(overlap[i, j])
            norm = float(distances[i, j])
            direction = delta[i, j] / norm if norm > 1.0e-10 else np.array([1.0, 0.0, 0.0])
            vector += direction * penetration
            weights += penetration
            if penetration > deepest_penetration:
                deepest_penetration = penetration
                deepest_direction = direction
        norm_vector = float(np.linalg.norm(vector))
        if norm_vector <= 1.0e-10:
            direction = deepest_direction
        else:
            direction = vector / norm_vector
        if direction is None:
            return np.asarray(placed_positions, dtype=float), 0.0
        step = min(0.12, max(0.025, 0.65 * maximum_penetration + 0.01))
        remaining = maximum_total_translation_angstrom - float(np.linalg.norm(total_translation))
        if remaining <= 1.0e-8:
            break
        step = min(step, remaining)
        shift = direction * step
        adjusted += shift
        total_translation += shift
    return adjusted, float(np.linalg.norm(total_translation))


def _combined_arrays(support: Mapping[str, Any], cluster: Mapping[str, Any]) -> dict[str, list[Any]]:
    left_count = len(support["species"])
    right_count = len(cluster["species"])
    left_arrays = support.get("arrays", {})
    right_arrays = cluster.get("arrays", {})
    combined: dict[str, list[Any]] = {}
    for name in sorted(set(left_arrays) | set(right_arrays)):
        left = left_arrays.get(name, [None] * left_count)
        right = right_arrays.get(name, [None] * right_count)
        if not isinstance(left, list) or len(left) != left_count or not isinstance(right, list) or len(right) != right_count:
            raise ControlledDockingError(f"arrays.{name} must be an atom-aligned list in each input structure")
        combined[name] = deepcopy(left) + deepcopy(right)
    source_roles = combined.get("role")
    if source_roles is not None and any(item is not None for item in source_roles):
        combined.setdefault("source_role", deepcopy(source_roles))
    combined["role"] = ["support"] * left_count + ["cluster"] * right_count
    atom_ids = combined.get("atom_id")
    if atom_ids is None:
        atom_ids = [f"support:atom-{i:06d}" for i in range(left_count)] + [f"cluster:atom-{i:06d}" for i in range(right_count)]
    if any(item is None or not str(item).strip() for item in atom_ids) or len(set(map(str, atom_ids))) != len(atom_ids):
        raise ControlledDockingError("combined atom_id values must be non-empty and globally unique")
    combined["atom_id"] = [str(item) for item in atom_ids]
    return combined


def dock_finite_cluster_on_support(
    support_structure: Any,
    cluster_structure: Any,
    n_candidates: int,
    *,
    distance_range_angstrom: Sequence[float],
    forbidden_pair_min_distance: Sequence[Mapping[str, Any]] | None = None,
    minimum_interfragment_distance_angstrom: float | None = None,
    covalent_scale: float = 0.65,
    random_seed: int = 0,
    max_attempts_per_candidate: int = 200,
    duplicate_rmsd_tolerance_angstrom: float = 0.05,
) -> dict[str, Any]:
    """Sample distinct rigid-body cluster placements around a support.

    ``distance_range_angstrom`` is the center-of-geometry separation range.
    ``fragment_id`` values are preserved verbatim; ``role`` is assigned as
    ``support``/``cluster``. Atom-pair selectors accept ``role:value``,
    ``element:value``, ``fragment_id:value`` or any named per-atom array.
    """
    if isinstance(n_candidates, bool) or not isinstance(n_candidates, int) or not 1 <= n_candidates <= 200:
        raise ControlledDockingError("n_candidates must be an integer from 1 to 200")
    if isinstance(random_seed, bool) or not isinstance(random_seed, int) or random_seed < 0:
        raise ControlledDockingError("random_seed must be an explicit non-negative integer")
    if isinstance(max_attempts_per_candidate, bool) or not isinstance(max_attempts_per_candidate, int) or max_attempts_per_candidate < 1:
        raise ControlledDockingError("max_attempts_per_candidate must be a positive integer")
    if not isinstance(distance_range_angstrom, Sequence) or isinstance(distance_range_angstrom, (str, bytes)) or len(distance_range_angstrom) != 2:
        raise ControlledDockingError("distance_range_angstrom must contain [minimum, maximum]")
    min_distance = _finite_number(distance_range_angstrom[0], "distance_range_angstrom[0]", positive=True)
    max_distance = _finite_number(distance_range_angstrom[1], "distance_range_angstrom[1]", positive=True)
    if max_distance <= min_distance:
        raise ControlledDockingError("distance_range_angstrom maximum must exceed minimum")
    global_minimum = None if minimum_interfragment_distance_angstrom is None else _finite_number(
        minimum_interfragment_distance_angstrom, "minimum_interfragment_distance_angstrom", positive=True
    )
    duplicate_tolerance = _finite_number(duplicate_rmsd_tolerance_angstrom, "duplicate_rmsd_tolerance_angstrom", positive=True)
    covalent_scale = _finite_number(covalent_scale, "covalent_scale", positive=True)
    if covalent_scale > 2.0:
        raise ControlledDockingError("covalent_scale must be in (0, 2]")

    support = _structure_mapping(support_structure, "support_structure")
    cluster = _structure_mapping(cluster_structure, "cluster_structure")
    for label, structure in (("support_structure", support), ("cluster_structure", cluster)):
        _string_array(structure, "fragment_id", required=True)
        if "atom_id" not in structure.get("arrays", {}):
            structure["arrays"]["atom_id"] = [f"{label.split('_')[0]}:atom-{i:06d}" for i in range(len(structure["species"]))]
        _string_array(structure, "atom_id", required=True)
    combined_arrays = _combined_arrays(support, cluster)
    rules = list(forbidden_pair_min_distance or [])
    support_positions = np.asarray(support["positions_angstrom"], dtype=float)
    cluster_positions = np.asarray(cluster["positions_angstrom"], dtype=float)
    support_center = support_positions.mean(axis=0)
    cluster_center = cluster_positions.mean(axis=0)
    cluster_zero = cluster_positions - cluster_center
    rng = np.random.default_rng(random_seed)
    accepted: list[dict[str, Any]] = []
    rejected_attempts = 0
    duplicate_attempts = 0
    attempts = 0
    maximum_attempts = n_candidates * max_attempts_per_candidate

    while len(accepted) < n_candidates and attempts < maximum_attempts:
        attempts += 1
        rotation = _random_rotation(rng)
        direction = rng.normal(size=3)
        norm = float(np.linalg.norm(direction))
        if norm <= 1e-12:
            continue
        direction /= norm
        separation = float(rng.uniform(min_distance, max_distance))
        rotated = cluster_zero @ rotation.T
        placed = rotated + support_center + direction * separation
        placed, contact_adjustment = _repair_mild_covalent_contacts(
            support, cluster, support_positions, placed, global_minimum, covalent_scale
        )
        passes, violations = _pair_constraints_pass(
            support, cluster, support_positions, placed, rules, global_minimum, covalent_scale
        )
        if not passes:
            rejected_attempts += 1
            continue
        merged_positions = np.vstack([support_positions, placed])
        if any(
            _aligned_rmsd(item["structure"]["positions_angstrom"], merged_positions) < duplicate_tolerance
            for item in accepted
        ):
            duplicate_attempts += 1
            continue
        actual_separation = float(np.linalg.norm(placed.mean(axis=0) - support_center))
        structure = {
            "schema_version": SCHEMA_VERSION,
            "backend": "numpy_rigid_body_docking",
            "structure_type": "support_cluster_candidate",
            "atom_count": len(support["species"]) + len(cluster["species"]),
            "species": list(support["species"]) + list(cluster["species"]),
            "positions_angstrom": merged_positions.tolist(),
            "cell_angstrom": deepcopy(support.get("cell_angstrom", [[0.0] * 3 for _ in range(3)])),
            "periodic_boundary_conditions": deepcopy(support.get("periodic_boundary_conditions", [False, False, False])),
            "arrays": deepcopy(combined_arrays),
            "constraints": deepcopy(support.get("constraints", [])),
            "metadata": {
                "operation_id": DOCK_OPERATION_ID,
                "support_atom_count": len(support["species"]),
                "cluster_atom_count": len(cluster["species"]),
                "center_separation_angstrom": actual_separation,
                "requested_center_separation_angstrom": separation,
                "automatic_contact_adjustment_angstrom": contact_adjustment,
                "rotation_matrix": rotation.tolist(),
                "approach_direction": direction.tolist(),
            },
        }
        accepted.append({
            "candidate_id": f"dock-{len(accepted):03d}",
            "structure": structure,
            "center_separation_angstrom": actual_separation,
            "automatic_contact_adjustment_angstrom": contact_adjustment,
            "forbidden_pair_constraints_passed": True,
            "topology_preserved": None,
            "energy_ev": None,
            "status": "UNAPPROVED_REVIEW_ONLY",
        })

    status = "CANDIDATES_READY_FOR_REVIEW" if len(accepted) == n_candidates else (
        "PARTIAL_CANDIDATES" if accepted else "NO_VALID_CANDIDATES"
    )
    result = {
        "schema_version": SCHEMA_VERSION,
        "operation_id": DOCK_OPERATION_ID,
        "status": status,
        "requested_candidate_count": n_candidates,
        "candidate_count": len(accepted),
        "attempt_count": attempts,
        "rejected_constraint_attempts": rejected_attempts,
        "duplicate_attempts": duplicate_attempts,
        "parameters": {
            "distance_range_angstrom": [min_distance, max_distance],
            "distance_semantics": "center_of_geometry_separation",
            "minimum_interfragment_distance_angstrom": global_minimum,
            "covalent_scale": covalent_scale,
            "contact_adjustment": "deterministic rigid-body repulsion up to 0.6 angstrom",
            "forbidden_pair_min_distance": deepcopy(rules),
            "random_seed": random_seed,
        },
        "candidates": accepted,
        "approval": {"scientific_approval": False, "production_ready": False, "state": "UNAPPROVED_REVIEW_ONLY"},
    }
    result["candidate_set_sha256"] = _canonical_sha256({k: v for k, v in result.items() if k != "candidate_set_sha256"})
    return result


def _scope_mask(structure: Mapping[str, Any], scope: Mapping[str, Any] | None) -> list[bool]:
    count = len(structure["species"])
    if scope is None:
        return [True] * count
    if not isinstance(scope, Mapping):
        raise ControlledDockingError("topology.scope must be an object")
    arrays = structure.get("arrays", {})
    mask = [True] * count
    for field in ("role", "fragment_id"):
        accepted = scope.get(field)
        if accepted is None:
            continue
        if not isinstance(accepted, list) or not accepted:
            raise ControlledDockingError(f"topology.scope.{field} must be a non-empty list")
        values = arrays.get(field)
        if not isinstance(values, list) or len(values) != count:
            raise ControlledDockingError(f"topology scope requires arrays.{field}")
        allowed = {str(item) for item in accepted}
        mask = [keep and str(values[i]) in allowed for i, keep in enumerate(mask)]
    return mask


def _pair_cutoff(cutoffs: Mapping[str, Any], element_a: str, element_b: str) -> float | None:
    key = "-".join(sorted((element_a, element_b)))
    value = cutoffs.get(key, cutoffs.get("default"))
    if value is None:
        return None
    return _finite_number(value, f"new_bond_cutoffs_angstrom.{key}", positive=True)


def _topology_report(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    topology: Mapping[str, Any],
    *,
    bond_stretch_factor: float,
    bond_tolerance_angstrom: float,
) -> dict[str, Any]:
    if not isinstance(topology, Mapping):
        raise ControlledDockingError("an explicit topology graph is required for topology-preserving relaxation")
    bonds = topology.get("bonds")
    if not isinstance(bonds, list):
        raise ControlledDockingError("topology.bonds must be an explicit list; connectivity is never guessed")
    cutoffs = topology.get("new_bond_cutoffs_angstrom")
    if not isinstance(cutoffs, Mapping) or not cutoffs:
        raise ControlledDockingError("topology.new_bond_cutoffs_angstrom is required to detect new bonds and proton transfer")
    before_ids = _string_array(before, "atom_id", required=True)
    after_ids = _string_array(after, "atom_id", required=True)
    if before_ids != after_ids:
        return {"topology_preserved": False, "reason": "atom_id order changed during relaxation", "broken_bonds": [], "unexpected_bonds": []}
    before_positions = np.asarray(before["positions_angstrom"], dtype=float)
    after_positions = np.asarray(after["positions_angstrom"], dtype=float)
    index = {atom_id: i for i, atom_id in enumerate(before_ids)}
    scope_mask = _scope_mask(before, topology.get("scope"))
    expected_pairs: set[tuple[int, int]] = set()
    broken: list[dict[str, Any]] = []
    for bond_index, bond in enumerate(bonds):
        if not isinstance(bond, Mapping):
            raise ControlledDockingError(f"topology.bonds[{bond_index}] must be an object")
        atom_a = str(bond.get("atom1_id", ""))
        atom_b = str(bond.get("atom2_id", ""))
        if atom_a not in index or atom_b not in index or atom_a == atom_b:
            raise ControlledDockingError(f"topology.bonds[{bond_index}] references unknown or identical atom IDs")
        i, j = index[atom_a], index[atom_b]
        if not (scope_mask[i] and scope_mask[j]):
            continue
        pair = tuple(sorted((i, j)))
        if pair in expected_pairs:
            raise ControlledDockingError(f"topology contains duplicate bond {atom_a!r}--{atom_b!r}")
        expected_pairs.add(pair)
        before_distance = float(np.linalg.norm(before_positions[i] - before_positions[j]))
        after_distance = float(np.linalg.norm(after_positions[i] - after_positions[j]))
        distance_range = bond.get("distance_range_angstrom")
        if distance_range is not None:
            if not isinstance(distance_range, list) or len(distance_range) != 2:
                raise ControlledDockingError(f"topology.bonds[{bond_index}].distance_range_angstrom must be [min, max]")
            lower = _finite_number(distance_range[0], "bond distance lower bound", positive=True)
            upper = _finite_number(distance_range[1], "bond distance upper bound", positive=True)
        else:
            lower = max(0.1, before_distance / bond_stretch_factor - bond_tolerance_angstrom)
            upper = before_distance * bond_stretch_factor + bond_tolerance_angstrom
        if after_distance < lower or after_distance > upper:
            broken.append({"atom1_id": atom_a, "atom2_id": atom_b, "before_distance_angstrom": before_distance,
                           "after_distance_angstrom": after_distance, "allowed_range_angstrom": [lower, upper]})

    unexpected: list[dict[str, Any]] = []
    species = before["species"]
    for i in range(len(species)):
        if not scope_mask[i]:
            continue
        for j in range(i + 1, len(species)):
            if not scope_mask[j] or (i, j) in expected_pairs:
                continue
            cutoff = _pair_cutoff(cutoffs, str(species[i]), str(species[j]))
            if cutoff is None:
                continue
            distance = float(np.linalg.norm(after_positions[i] - after_positions[j]))
            if distance < cutoff:
                mobile_ids = {str(item) for item in topology.get("mobile_proton_atom_ids", [])}
                unexpected.append({"atom1_id": before_ids[i], "atom2_id": before_ids[j],
                                    "distance_angstrom": distance, "new_bond_cutoff_angstrom": cutoff,
                                    "proton_transfer_suspected": bool({before_ids[i], before_ids[j]} & mobile_ids)})
    return {
        "topology_preserved": not broken and not unexpected,
        "scope": deepcopy(topology.get("scope", "all atoms")),
        "expected_bond_count": len(expected_pairs),
        "broken_bonds": broken,
        "unexpected_bonds": unexpected,
        "proton_transfer_suspected": any(item["proton_transfer_suspected"] for item in unexpected),
        "new_bond_detection": "ELEMENT_PAIR_CUTOFFS",
    }


def _contact_fingerprint(structure: Mapping[str, Any], cutoff: float) -> str:
    positions = np.asarray(structure["positions_angstrom"], dtype=float)
    arrays = structure.get("arrays", {})
    roles = arrays.get("role", [""] * len(positions))
    fragments = arrays.get("fragment_id", [""] * len(positions))
    grouped: dict[tuple[str, str, str, str], int] = {}
    for i in range(len(positions)):
        for j in range(i + 1, len(positions)):
            if str(roles[i]) == str(roles[j]):
                continue
            if float(np.linalg.norm(positions[i] - positions[j])) > cutoff:
                continue
            left = (str(roles[i]), str(fragments[i]))
            right = (str(roles[j]), str(fragments[j]))
            first, second = sorted((left, right))
            key = (first[0], first[1], second[0], second[1])
            grouped[key] = grouped.get(key, 0) + 1
    return _canonical_sha256([[*key, value] for key, value in sorted(grouped.items())])


def _make_mace_calculator(calculator_name: str, calculator_options: Mapping[str, Any] | None):
    normalized = calculator_name.strip().lower().replace("-", "_")
    if normalized not in {"mace_mp", "mace_mp_0", "mace"}:
        raise ControlledDockingError(f"unsupported named calculator adapter {calculator_name!r}")
    try:
        from mace.calculators import mace_mp
    except ImportError as exc:
        raise OptionalCalculatorUnavailable(
            "MACE calculator requested but optional package 'mace-torch' is not installed; "
            "install it in the MLIP environment, not in the Pipeline Core requirements"
        ) from exc
    options = dict(calculator_options or {})
    model = options.pop("model", "medium")
    device = options.pop("device", "cpu")
    default_dtype = options.pop("default_dtype", "float32")
    return mace_mp(model=model, device=device, default_dtype=default_dtype, **options)


def _ase_relax(
    structure: Mapping[str, Any],
    calculator: Any,
    fmax: float,
    max_steps: int,
    *,
    optimizer_name: str = "BFGS",
    maxstep_angstrom: float = 0.05,
) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        from ase import Atoms
        from ase.optimize import BFGS, FIRE, LBFGS
    except ImportError as exc:
        raise OptionalCalculatorUnavailable(
            "ASE relaxation requested but ASE is not installed; install the optional structure-plugin requirements"
        ) from exc
    optimizer_classes = {"BFGS": BFGS, "LBFGS": LBFGS, "FIRE": FIRE}
    normalized_optimizer = str(optimizer_name).strip().upper()
    if normalized_optimizer not in optimizer_classes:
        raise ControlledDockingError("optimizer_name must be one of BFGS, LBFGS, or FIRE")
    atoms = Atoms(
        symbols=structure["species"],
        positions=np.asarray(structure["positions_angstrom"], dtype=float),
        cell=np.asarray(structure.get("cell_angstrom", np.zeros((3, 3))), dtype=float),
        pbc=np.asarray(structure.get("periodic_boundary_conditions", [False, False, False]), dtype=bool),
    )
    atoms.calc = calculator
    optimizer = optimizer_classes[normalized_optimizer](atoms, logfile=None, maxstep=maxstep_angstrom)
    converged = bool(optimizer.run(fmax=fmax, steps=max_steps))
    forces = np.asarray(atoms.get_forces(), dtype=float)
    energy = float(atoms.get_potential_energy())
    updated = deepcopy(dict(structure))
    updated["positions_angstrom"] = np.asarray(atoms.get_positions(), dtype=float).tolist()
    return updated, {
        "energy_ev": energy,
        "max_force_ev_per_angstrom": float(np.max(np.linalg.norm(forces, axis=1))) if len(forces) else 0.0,
        "converged": converged,
        "optimizer": f"ASE {normalized_optimizer}",
        "maxstep_angstrom": maxstep_angstrom,
    }


def _apply_relaxer(relaxer: Callable[..., Any], structure: Mapping[str, Any], calculator: Any, fmax: float, max_steps: int):
    result = relaxer(deepcopy(dict(structure)), calculator=calculator, fmax=fmax, max_steps=max_steps)
    if isinstance(result, tuple) and len(result) == 2:
        updated, diagnostics = result
    elif isinstance(result, Mapping) and "structure" in result:
        updated = result["structure"]
        diagnostics = {k: deepcopy(v) for k, v in result.items() if k != "structure"}
    else:
        updated, diagnostics = result, {}
    normalized = _structure_mapping(updated, "relaxer output")
    merged_diagnostics = dict(diagnostics) if isinstance(diagnostics, Mapping) else {}
    return normalized, merged_diagnostics


def _metadata_preserved(before: Mapping[str, Any], after: Mapping[str, Any]) -> tuple[bool, list[str]]:
    errors = []
    for key in ("atom_id", "fragment_id", "role"):
        try:
            left = _string_array(before, key, required=True)
            right = _string_array(after, key, required=True)
            if left != right:
                errors.append(f"arrays.{key} changed during relaxation")
        except ControlledDockingError as exc:
            errors.append(str(exc))
    if before["species"] != after["species"]:
        errors.append("species/order changed during relaxation")
    return not errors, errors


def _select_structurally_diverse(
    candidates: list[dict[str, Any]], n_keep: int, *, rmsd_threshold: float, coordination_cutoff: float
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not candidates or n_keep <= 0:
        return [], candidates
    fingerprints = {
        item["candidate_id"]: _contact_fingerprint(item["structure"], coordination_cutoff)
        for item in candidates
    }
    selected: list[dict[str, Any]] = [candidates[0]]
    remaining = candidates[1:]
    audit = [{"candidate_id": candidates[0]["candidate_id"], "reason": "stable first candidate; no energy ranking"}]
    while remaining and len(selected) < n_keep:
        scored = []
        selected_fingerprints = {fingerprints[item["candidate_id"]] for item in selected}
        for index, item in enumerate(remaining):
            new_fingerprint = fingerprints[item["candidate_id"]] not in selected_fingerprints
            nearest_rmsd = min(
                _aligned_rmsd(item["structure"]["positions_angstrom"], chosen["structure"]["positions_angstrom"])
                for chosen in selected
            )
            distinct_geometry = nearest_rmsd >= rmsd_threshold
            scored.append(((int(new_fingerprint), int(distinct_geometry), nearest_rmsd, -index), item))
        _, chosen = max(scored, key=lambda pair: pair[0])
        selected.append(chosen)
        remaining.remove(chosen)
        audit.append({
            "candidate_id": chosen["candidate_id"],
            "reason": "new coordination fingerprint preferred, then maximum minimum aligned RMSD",
            "coordination_fingerprint": fingerprints[chosen["candidate_id"]],
        })
    selected_ids = {item["candidate_id"] for item in selected}
    nonselected = [item for item in candidates if item["candidate_id"] not in selected_ids]
    return selected, audit + [{"nonselected_candidate_ids": [item["candidate_id"] for item in nonselected]}]


def pre_relax_and_filter_candidates(
    candidate_set: Mapping[str, Any],
    *,
    topology: Mapping[str, Any],
    calculator: Any = None,
    calculator_name: str | None = None,
    calculator_options: Mapping[str, Any] | None = None,
    calculator_factory: Callable[[], Any] | None = None,
    fmax: float = 0.05,
    max_steps: int = 200,
    optimizer_name: str = "BFGS",
    maxstep_angstrom: float = 0.05,
    min_interatomic_distance_angstrom: float = DEFAULT_MIN_INTERATOMIC_DISTANCE_ANGSTROM,
    n_keep: int = 10,
    minimum_selected_candidates: int = 1,
    selection_policy: str = "structural_diversity",
    rmsd_threshold_angstrom: float = 0.15,
    coordination_fingerprint_cutoff_angstrom: float = 3.0,
    bond_stretch_factor: float = 1.6,
    bond_tolerance_angstrom: float = 0.35,
    topology_failure_policy: str = "reject",
    relaxer: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Optionally relax candidates and filter any topology-changing geometry.

    ``topology`` must include an explicit ``bonds`` graph and
    ``new_bond_cutoffs_angstrom`` (element-pair keys or ``default``). The latter
    detects unexpected bond formation, including donor-H transfer patterns.
    Supply an ASE Calculator or ``calculator_name='mace_mp'`` for relaxation.
    A ``relaxer`` callback is an explicit test/adapter seam; it receives a
    StructureMapping and a calculator and returns a StructureMapping plus diagnostics.
    """
    if not isinstance(candidate_set, Mapping) or not isinstance(candidate_set.get("candidates"), list):
        raise ControlledDockingError("candidate_set.candidates must be a list")
    force_limit = _finite_number(fmax, "fmax", positive=True)
    maximum_step = _finite_number(maxstep_angstrom, "maxstep_angstrom", positive=True)
    minimum_distance = _finite_number(
        min_interatomic_distance_angstrom, "min_interatomic_distance_angstrom", positive=True
    )
    normalized_optimizer = str(optimizer_name).strip().upper()
    if normalized_optimizer not in {"BFGS", "LBFGS", "FIRE"}:
        raise ControlledDockingError("optimizer_name must be one of BFGS, LBFGS, or FIRE")
    if isinstance(max_steps, bool) or not isinstance(max_steps, int) or max_steps < 1:
        raise ControlledDockingError("max_steps must be a positive integer")
    if isinstance(n_keep, bool) or not isinstance(n_keep, int) or n_keep < 1:
        raise ControlledDockingError("n_keep must be a positive integer")
    if (
        isinstance(minimum_selected_candidates, bool)
        or not isinstance(minimum_selected_candidates, int)
        or minimum_selected_candidates < 1
        or minimum_selected_candidates > n_keep
    ):
        raise ControlledDockingError(
            "minimum_selected_candidates must be a positive integer no greater than n_keep"
        )
    if selection_policy != "structural_diversity":
        raise ControlledDockingError("selection_policy must be 'structural_diversity'; energy ranking is not supported")
    if topology_failure_policy not in {"reject", "retain_diagnostic"}:
        raise ControlledDockingError("topology_failure_policy must be 'reject' or 'retain_diagnostic'")
    rmsd_threshold = _finite_number(rmsd_threshold_angstrom, "rmsd_threshold_angstrom", positive=True)
    coordination_cutoff = _finite_number(coordination_fingerprint_cutoff_angstrom, "coordination_fingerprint_cutoff_angstrom", positive=True)
    stretch = _finite_number(bond_stretch_factor, "bond_stretch_factor", positive=True)
    tolerance = _finite_number(bond_tolerance_angstrom, "bond_tolerance_angstrom", positive=True)
    if stretch <= 1.0:
        raise ControlledDockingError("bond_stretch_factor must exceed 1.0")
    if not isinstance(topology, Mapping):
        raise ControlledDockingError("topology must be an explicit graph mapping")
    if "bonds" not in topology or "new_bond_cutoffs_angstrom" not in topology:
        raise ControlledDockingError("topology requires bonds and new_bond_cutoffs_angstrom for full topology conservation checks")

    # Preflight candidates before constructing or invoking any external calculator.
    eligible: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    topology_rejected: list[dict[str, Any]] = []
    for index, raw in enumerate(candidate_set["candidates"]):
        if not isinstance(raw, Mapping) or not isinstance(raw.get("structure"), Mapping):
            raise ControlledDockingError(f"candidate_set.candidates[{index}] requires candidate_id and structure")
        candidate_id = str(raw.get("candidate_id") or f"candidate-{index:03d}")
        original = _structure_mapping(raw["structure"], f"{candidate_id}.structure")
        atom_ids = _string_array(original, "atom_id") or [
            f"{candidate_id}:atom-{i:06d}" for i in range(len(original["species"]))
        ]
        steric_report = minimum_interatomic_distance_report(
            original["positions_angstrom"], species=original["species"], atom_ids=atom_ids,
            min_interatomic_distance_angstrom=minimum_distance,
        )
        if steric_report["status"] != "PASS":
            topology_rejected.append({
                "candidate_id": candidate_id, "structure": original,
                "steric_report": steric_report, "topology_preserved": False,
                "status": "REJECTED_STERIC_CLASH",
                "reason": format_interatomic_distance_violations(steric_report),
            })
            continue
        eligible.append((candidate_id, original, steric_report))

    if not eligible:
        details = " | ".join(f"{item['candidate_id']}: {item['reason']}" for item in topology_rejected)
        raise ControlledDockingError(
            "all candidates were intercepted by the pre-relaxation minimum interatomic distance gate; "
            "no Calculator or optimizer was created: " + details
        )

    calc = calculator
    if calculator_factory is not None:
        calc = calculator_factory()
    elif calculator_name:
        calc = _make_mace_calculator(calculator_name, calculator_options)
    elif isinstance(calculator, str):
        calc = _make_mace_calculator(calculator, calculator_options)

    processed: list[dict[str, Any]] = []
    downgraded: list[dict[str, Any]] = []
    relax_requested = calc is not None
    for candidate_id, original, steric_report in eligible:
        updated = deepcopy(original)
        relax_info: dict[str, Any] = {"requested": relax_requested, "performed": False, "converged": None}
        if relax_requested:
            if relaxer is not None:
                updated, relax_info = _apply_relaxer(relaxer, original, calc, force_limit, max_steps)
            else:
                updated, relax_info = _ase_relax(
                    original, calc, force_limit, max_steps,
                    optimizer_name=normalized_optimizer, maxstep_angstrom=maximum_step,
                )
            relax_info = {"requested": True, "performed": True, **dict(relax_info)}
        updated_atom_ids = _string_array(updated, "atom_id") or [
            f"{candidate_id}:atom-{i:06d}" for i in range(len(updated["species"]))
        ]
        steric_after_report = minimum_interatomic_distance_report(
            updated["positions_angstrom"], species=updated["species"], atom_ids=updated_atom_ids,
            min_interatomic_distance_angstrom=minimum_distance,
        )
        metadata_ok, metadata_errors = _metadata_preserved(original, updated)
        if steric_after_report["status"] != "PASS":
            topo = {
                "topology_preserved": False,
                "reason": "post-relaxation minimum interatomic distance gate failed",
                "steric_report": steric_after_report,
                "steric_gate_passed": False,
                "metadata_errors": [],
                "broken_bonds": [],
                "unexpected_bonds": [],
            }
        elif not metadata_ok:
            topo = {"topology_preserved": False, "reason": "atom or fragment metadata changed", "metadata_errors": metadata_errors,
                    "broken_bonds": [], "unexpected_bonds": [], "steric_gate_passed": True}
        else:
            topo = _topology_report(original, updated, topology, bond_stretch_factor=stretch, bond_tolerance_angstrom=tolerance)
            topo["steric_gate_passed"] = True
        max_force = relax_info.get("max_force_ev_per_angstrom")
        force_gate_passed = (not relax_requested) or (
            max_force is not None
            and math.isfinite(float(max_force))
            and float(max_force) <= force_limit
            and relax_info.get("converged") is not False
        )
        if not force_gate_passed:
            topo = {**topo, "topology_preserved": False, "force_gate_passed": False,
                    "force_gate_reason": "relaxation did not provide a converged max-force receipt within fmax"}
        else:
            topo = {**topo, "force_gate_passed": True}
        record = {
            "candidate_id": candidate_id,
            "structure": updated,
            "steric_report_before_relaxation": steric_report,
            "steric_report_after_relaxation": steric_after_report,
            "energy_ev": relax_info.get("energy_ev"),
            "max_force_ev_per_angstrom": relax_info.get("max_force_ev_per_angstrom"),
            "relaxation": relax_info,
            "topology_preserved": bool(topo.get("topology_preserved")),
            "topology_report": topo,
            "status": "UNAPPROVED_REVIEW_ONLY" if topo.get("topology_preserved") else (
                "REJECTED_FORCE_GATE" if not force_gate_passed else (
                    "REJECTED_STERIC_CLASH" if topo.get("steric_gate_passed") is False else "REJECTED_TOPOLOGY_CHANGE"
                )
            ),
        }
        if record["topology_preserved"]:
            processed.append(record)
        else:
            topology_rejected.append(record)
            if topology_failure_policy == "retain_diagnostic":
                record["status"] = "DOWNGRADED_TOPOLOGY_NOT_PRESERVED"
                downgraded.append(record)

    selected, selection_audit = _select_structurally_diverse(
        processed, min(n_keep, len(processed)), rmsd_threshold=rmsd_threshold,
        coordination_cutoff=coordination_cutoff,
    )
    if len(selected) < minimum_selected_candidates:
        raise ControlledDockingError(
            "structural-diversity/topology/force gates retained "
            f"{len(selected)} candidates, below minimum_selected_candidates="
            f"{minimum_selected_candidates}"
        )
    selected_ids = {item["candidate_id"] for item in selected}
    nonselected = [item for item in processed if item["candidate_id"] not in selected_ids]
    status = "CANDIDATES_FILTERED_REVIEW_ONLY" if selected else (
        "ALL_CANDIDATES_REJECTED" if topology_rejected else "NO_CANDIDATES"
    )
    result = {
        "schema_version": SCHEMA_VERSION,
        "operation_id": RELAX_OPERATION_ID,
        "status": status,
        "relaxation_performed": relax_requested,
        "calculator": {
            "name": calculator_name or (type(calc).__name__ if calc is not None else "not-configured"),
            "optional_dependency": "ASE Calculator interface; MACE adapter loaded only on request",
        },
        "parameters": {
            "fmax_ev_per_angstrom": force_limit,
            "max_steps": max_steps,
            "optimizer_name": normalized_optimizer,
            "maxstep_angstrom": maximum_step,
            "min_interatomic_distance_angstrom": minimum_distance,
            "selection_policy": selection_policy,
            "n_keep": n_keep,
            "minimum_selected_candidates": minimum_selected_candidates,
            "rmsd_threshold_angstrom": rmsd_threshold,
            "coordination_fingerprint_cutoff_angstrom": coordination_cutoff,
            "bond_stretch_factor": stretch,
            "bond_tolerance_angstrom": tolerance,
            "topology_failure_policy": topology_failure_policy,
        },
        "selected_candidate_count": len(selected),
        "selected_candidates": selected,
        "nonselected_candidates": nonselected,
        "topology_rejected_candidates": topology_rejected,
        "downgraded_candidates": downgraded,
        "selection_audit": selection_audit,
        "selection_invariants": {
            "energy_used_for_selection": False,
            "energy_sorting": "PROHIBITED",
            "topology_preserved_required_for_selection": True,
            "diversity_basis": ["coordination_fingerprint", "Kabsch_aligned_RMSD"],
        },
        "approval": {"scientific_approval": False, "production_ready": False, "state": "UNAPPROVED_REVIEW_ONLY"},
    }
    result["result_sha256"] = _canonical_sha256({k: v for k, v in result.items() if k != "result_sha256"})
    return result


__all__ = [
    "ControlledDockingError", "OptionalCalculatorUnavailable",
    "dock_finite_cluster_on_support", "pre_relax_and_filter_candidates",
]
