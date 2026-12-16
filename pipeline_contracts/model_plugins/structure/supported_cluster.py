"""Model-neutral geometry transforms for role-tagged non-periodic atomistic systems.

The algorithms in this module use only coordinates, role/fragment labels and
caller-supplied templates/thresholds.  No element, adsorbate, catalyst or
project-specific geometry is embedded in the implementation.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from pipeline_contracts.interatomic_distance import covalent_radii_for_species


def _ase_atoms_type():
    try:
        from ase import Atoms
    except ImportError as exc:
        raise RuntimeError("ASE is required for atomistic structure transforms") from exc
    return Atoms


def _require_atoms(value: Any, name: str):
    atoms_type = _ase_atoms_type()
    if not isinstance(value, atoms_type):
        raise TypeError(f"{name} must be an ase.Atoms instance")
    if len(value) == 0:
        raise ValueError(f"{name} must contain at least one atom")
    positions = np.asarray(value.get_positions(), dtype=float)
    if positions.shape != (len(value), 3) or not np.isfinite(positions).all():
        raise ValueError(f"{name} contains invalid Cartesian coordinates")
    return value


def _role_values(atoms: Any) -> np.ndarray:
    if "role" not in atoms.arrays:
        raise ValueError("structure requires a per-atom 'role' array")
    values = np.asarray(atoms.get_array("role")).astype(str)
    if values.shape != (len(atoms),) or any(not item.strip() for item in values):
        raise ValueError("every atom must carry a non-empty role label")
    return values


def _normalise(vector: Sequence[float], name: str) -> np.ndarray:
    value = np.asarray(vector, dtype=float)
    if value.shape != (3,) or not np.isfinite(value).all():
        raise ValueError(f"{name} must be a finite three-dimensional vector")
    norm = float(np.linalg.norm(value))
    if norm <= 1.0e-12:
        raise ValueError(f"{name} must be non-zero")
    return value / norm


def _rotation_between(source: Sequence[float], target: Sequence[float]) -> np.ndarray:
    """Return a deterministic proper rotation mapping source onto target."""
    a = _normalise(source, "source orientation")
    b = _normalise(target, "target orientation")
    cross = np.cross(a, b)
    sine = float(np.linalg.norm(cross))
    cosine = float(np.clip(np.dot(a, b), -1.0, 1.0))
    if sine <= 1.0e-12:
        if cosine > 0.0:
            return np.eye(3)
        trial = np.array([1.0, 0.0, 0.0])
        if abs(float(np.dot(a, trial))) > 0.9:
            trial = np.array([0.0, 1.0, 0.0])
        axis = _normalise(np.cross(a, trial), "antiparallel rotation axis")
        return 2.0 * np.outer(axis, axis) - np.eye(3)
    axis = cross / sine
    skew = np.array([
        [0.0, -axis[2], axis[1]],
        [axis[2], 0.0, -axis[0]],
        [-axis[1], axis[0], 0.0],
    ])
    angle = math.atan2(sine, cosine)
    return np.eye(3) + math.sin(angle) * skew + (1.0 - math.cos(angle)) * (skew @ skew)


def _rotation_about_axis(axis: Sequence[float], angle_radians: float) -> np.ndarray:
    """Return a deterministic proper rotation around a normalized Cartesian axis."""
    direction = _normalise(axis, "azimuth rotation axis")
    cosine = math.cos(float(angle_radians))
    sine = math.sin(float(angle_radians))
    skew = np.array([
        [0.0, -direction[2], direction[1]],
        [direction[2], 0.0, -direction[0]],
        [-direction[1], direction[0], 0.0],
    ])
    return np.eye(3) + sine * skew + (1.0 - cosine) * (skew @ skew)


def _template_data(
    template: Any,
    *,
    anchor_index: int | None = None,
    orientation_vector: Sequence[float] | None = None,
) -> tuple[list[str], np.ndarray, int, np.ndarray]:
    """Accept ASE Atoms or a JSON-like {symbols, positions, anchor_index, orientation_vector}."""
    if hasattr(template, "get_chemical_symbols") and hasattr(template, "get_positions"):
        symbols = list(template.get_chemical_symbols())
        positions = np.asarray(template.get_positions(), dtype=float)
        if anchor_index is None:
            anchor_index = getattr(template, "info", {}).get("anchor_index")
        if orientation_vector is None:
            orientation_vector = getattr(template, "info", {}).get("orientation_vector")
    elif isinstance(template, Mapping):
        symbols = template.get("symbols", template.get("species"))
        positions = np.asarray(
            template.get("positions_angstrom", template.get("positions")), dtype=float
        )
        if anchor_index is None:
            anchor_index = template.get("anchor_index")
        if orientation_vector is None:
            orientation_vector = template.get("orientation_vector")
    else:
        raise TypeError("template must be ase.Atoms or a mapping with symbols and positions")
    if not isinstance(symbols, (list, tuple)) or not symbols:
        raise ValueError("template symbols must be a non-empty sequence")
    if positions.shape != (len(symbols), 3) or not np.isfinite(positions).all():
        raise ValueError("template positions must be a finite N x 3 array")
    if isinstance(anchor_index, bool) or not isinstance(anchor_index, (int, np.integer)):
        raise ValueError("template anchor_index must be an explicit integer")
    anchor_index = int(anchor_index)
    if not 0 <= anchor_index < len(symbols):
        raise ValueError("template anchor_index is outside the template")
    if orientation_vector is None:
        orientation_vector = positions.mean(axis=0) - positions[anchor_index]
        if np.linalg.norm(orientation_vector) <= 1.0e-12:
            orientation_vector = [0.0, 0.0, 1.0]
    direction = _normalise(orientation_vector, "template orientation_vector")
    return [str(item) for item in symbols], positions, anchor_index, direction


def _covalent_radii(numbers: Sequence[int]) -> np.ndarray:
    try:
        from ase.data import chemical_symbols
    except ImportError as exc:
        raise RuntimeError("ASE element data are required for collision checking") from exc
    return covalent_radii_for_species([chemical_symbols[int(number)] for number in numbers])


def _collision_margins(
    existing: Any,
    new_symbols: Sequence[str],
    new_positions: np.ndarray,
    *,
    collision_scale: float,
    minimum_separation_angstrom: float,
) -> np.ndarray:
    from ase.data import atomic_numbers

    old_pos = np.asarray(existing.get_positions(), dtype=float)
    old_r = _covalent_radii(existing.get_atomic_numbers())
    new_numbers = [atomic_numbers[symbol] for symbol in new_symbols]
    new_r = _covalent_radii(new_numbers)
    distances = np.linalg.norm(new_positions[:, None, :] - old_pos[None, :, :], axis=2)
    thresholds = np.maximum(
        float(minimum_separation_angstrom),
        collision_scale * (new_r[:, None] + old_r[None, :]),
    )
    return distances - thresholds


def _required_class_counts(value: Mapping[str, int] | Sequence[str] | None) -> dict[str, int]:
    if value is None:
        return {}
    if isinstance(value, Mapping):
        result = {}
        for key, count in value.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError("required_site_classes keys must be non-empty strings")
            if isinstance(count, bool) or not isinstance(count, int) or count < 1:
                raise ValueError("required_site_classes values must be positive integers")
            result[key.strip()] = int(count)
        return result
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        result: dict[str, int] = {}
        for key in value:
            if not isinstance(key, str) or not key.strip():
                raise ValueError("required_site_classes entries must be non-empty strings")
            result[key.strip()] = result.get(key.strip(), 0) + 1
        return result
    raise TypeError("required_site_classes must be a mapping, sequence or None")


@dataclass(frozen=True)
class AdsorptionCandidate:
    """One collision-free adsorbate placement at a classified cluster site."""

    site_index: int
    site_class: str
    height_angstrom: float
    coordination_number: int
    atoms: Any
    normal_lift_angstrom: float = 0.0


@dataclass(frozen=True)
class AdsorptionBuildResult:
    """Classified sites and independently editable candidate structures."""

    candidates: tuple[AdsorptionCandidate, ...]
    site_records: tuple[dict[str, Any], ...]
    required_site_classes: dict[str, int]


def _support_surface_normal(
    support: np.ndarray,
    cluster: np.ndarray | None = None,
) -> tuple[np.ndarray, float]:
    """Estimate the outward carrier normal from its exposed local surface.

    A thick support is not a single PCA plane: a whole-structure PCA can
    mistake the stack direction for an in-plane axis.  When the supported
    cluster is available, its centroid identifies which carrier face is
    exposed.  We select atoms on that face first, then fit the local surface
    plane.  This also fixes the otherwise arbitrary sign of the fitted normal.
    """
    support = np.asarray(support, dtype=float)
    if support.ndim != 2 or support.shape[1] != 3 or len(support) < 3:
        raise ValueError("at least three finite support coordinates are required")
    if not np.isfinite(support).all():
        raise ValueError("support coordinates must be finite")

    origin = support.mean(axis=0)
    centered = support - origin

    def outermost_surface_indices(projections: np.ndarray) -> np.ndarray:
        """Prefer a discrete outer atomic layer; fall back for continuous surfaces."""
        order = np.argsort(projections, kind="stable")
        sorted_values = projections[order]
        # A single exposed plane has no depth spread along its normal.  In that
        # case every support atom belongs to the same surface layer; selecting
        # a fixed-size tail would arbitrarily retain a possibly collinear row.
        projection_span = float(np.ptp(sorted_values))
        support_span = float(np.max(np.ptp(support, axis=0)))
        if projection_span <= max(1.0e-8, 1.0e-8 * support_span):
            return np.arange(len(support), dtype=int)
        gaps = np.diff(sorted_values)
        if len(gaps) >= 2:
            # Keep zero and near-zero within-layer gaps in the baseline.  A
            # multilayer slab has many repeated in-plane projections but only
            # a few large inter-layer gaps; taking the median of positive gaps
            # alone would incorrectly treat the inter-layer spacing itself as
            # the typical gap.
            typical_gap = float(np.median(gaps))
            layer_gap_indices = np.flatnonzero(gaps > max(0.15, 3.0 * typical_gap))
            # Repeated atomic layers have comparable gaps.  Choose the last
            # significant gap, nearest the cluster-facing side, rather than
            # the first (lowest) inter-layer gap.
            for gap_index in layer_gap_indices[::-1]:
                upper_layer = order[int(gap_index) + 1:]
                if len(upper_layer) >= 3:
                    return upper_layer
        # No defensible inter-layer boundary was found.  Treat the support as
        # one continuous surface and fit all available atoms; an arbitrary
        # upper-quarter crop can be collinear and makes the normal depend on
        # input ordering for a perfectly planar carrier.
        return np.arange(len(support), dtype=int)

    if cluster is not None:
        cluster = np.asarray(cluster, dtype=float)
        if cluster.ndim != 2 or cluster.shape[1] != 3 or len(cluster) == 0:
            raise ValueError("cluster coordinates must be a non-empty N x 3 array")
        if not np.isfinite(cluster).all():
            raise ValueError("cluster coordinates must be finite")
        outward = cluster.mean(axis=0) - origin
        outward_norm = float(np.linalg.norm(outward))
        if outward_norm <= 1.0e-8:
            raise ValueError("cluster centroid does not identify an outward support direction")
        outward_direction = outward / outward_norm

        # Select the outermost quarter in the cluster-facing direction.  This
        # identifies the exposed layer before PCA, even when the support has
        # several stacked layers and is thicker than its lateral dimensions.
        projections = centered @ outward_direction
        top_indices = outermost_surface_indices(projections)
        top_layer = support[top_indices]
        local_centered = top_layer - top_layer.mean(axis=0)
        _, local_singular, local_vh = np.linalg.svd(local_centered, full_matrices=False)
        if len(local_singular) < 2 or local_singular[1] <= 1.0e-8:
            # Sparse directional selection can leave a line or a tiny patch.
            # Refit against the complete support rather than failing a valid
            # planar carrier whose surface layer has no independent spread.
            _, local_singular, local_vh = np.linalg.svd(centered, full_matrices=False)
        if len(local_singular) < 2 or local_singular[1] <= 1.0e-8:
            raise ValueError("support atoms do not define a stable surface plane")
        normal = _normalise(local_vh[-1], "support surface normal")
        alignment = float(np.dot(normal, outward_direction))
        if abs(alignment) <= 0.12:
            # The cluster centroid can lie tangentially to a degenerate/small
            # support fixture.  It then cannot determine the face sign; use a
            # deterministic Cartesian convention instead of rejecting a
            # geometrically valid support plane.
            dominant_axis = int(np.argmax(np.abs(normal)))
            if normal[dominant_axis] < 0.0:
                normal = -normal
        elif alignment < 0.0:
            normal = -normal
    else:
        # Without a cluster or an explicit outward vector the exposed side is
        # unknowable for a thick support.  Retain a deterministic PCA fallback
        # for thin, approximately planar supports.
        _, singular_values, vh = np.linalg.svd(centered, full_matrices=False)
        if len(singular_values) < 2 or singular_values[1] <= 1.0e-8:
            raise ValueError("support atoms do not define a stable surface plane")
        normal = _normalise(vh[-1], "support surface normal")
        projections = centered @ normal
        top_indices = outermost_surface_indices(projections)
        top_layer = support[top_indices]
        local_centered = top_layer - top_layer.mean(axis=0)
        _, local_singular, local_vh = np.linalg.svd(local_centered, full_matrices=False)
        if len(local_singular) >= 2 and local_singular[1] > 1.0e-8:
            local_normal = _normalise(local_vh[-1], "top-layer surface normal")
            outward = top_layer.mean(axis=0) - origin
            alignment = float(np.dot(outward, local_normal))
            if abs(alignment) > 1.0e-8:
                normal = local_normal if alignment > 0.0 else -local_normal

    surface_projection = float(np.quantile(support @ normal, 0.95))
    return normal, surface_projection

def classify_cluster_sites(
    structure: Any,
    *,
    coordination_cutoff_angstrom: float = 3.2,
    interface_height_angstrom: float = 2.6,
    interface_contact_angstrom: float = 2.8,
    top_height_tolerance_angstrom: float = 1.0,
    edge_max_coordination: int = 5,
) -> list[dict[str, Any]]:
    """Classify cluster atoms as interface/top/edge/terrace using geometry only.

    The support surface normal is the least-variance PCA axis of support atoms,
    oriented from the support toward the cluster.  Coordination counts use
    cluster-cluster distances only; proximity to the support is independent.
    """
    atoms = _require_atoms(structure, "structure")
    roles = _role_values(atoms)
    support_ids = np.flatnonzero(roles == "support")
    cluster_ids = np.flatnonzero(roles == "cluster")
    if len(support_ids) < 3 or len(cluster_ids) == 0:
        raise ValueError("classification requires at least three support atoms and one cluster atom")
    if np.any(atoms.pbc):
        raise ValueError("supported-cluster adsorption requires a non-periodic structure")
    values = (coordination_cutoff_angstrom, interface_height_angstrom,
              interface_contact_angstrom, top_height_tolerance_angstrom)
    if any(not math.isfinite(float(x)) or float(x) <= 0.0 for x in values):
        raise ValueError("geometric classification thresholds must be finite and positive")
    if isinstance(edge_max_coordination, bool) or not isinstance(edge_max_coordination, int) or edge_max_coordination < 0:
        raise ValueError("edge_max_coordination must be a non-negative integer")

    support = np.asarray(atoms.positions[support_ids], dtype=float)
    cluster = np.asarray(atoms.positions[cluster_ids], dtype=float)
    normal, surface_projection = _support_surface_normal(support, cluster)
    heights = cluster @ normal - surface_projection
    support_distances = np.linalg.norm(cluster[:, None, :] - support[None, :, :], axis=2).min(axis=1)
    cluster_distances = np.linalg.norm(cluster[:, None, :] - cluster[None, :, :], axis=2)
    coordination = (cluster_distances < float(coordination_cutoff_angstrom)).sum(axis=1) - 1
    highest = float(heights.max())

    records: list[dict[str, Any]] = []
    for local_index, atom_index in enumerate(cluster_ids):
        height = float(heights[local_index])
        cn = int(coordination[local_index])
        if height <= float(interface_height_angstrom) or support_distances[local_index] <= float(interface_contact_angstrom):
            site_class = "interface"
        elif height >= highest - float(top_height_tolerance_angstrom):
            site_class = "top"
        elif cn <= int(edge_max_coordination):
            site_class = "edge"
        else:
            site_class = "terrace"
        records.append({
            "atom_index": int(atom_index),
            "site_class": site_class,
            "height_angstrom": height,
            "coordination_number": cn,
            "support_distance_angstrom": float(support_distances[local_index]),
        })
    return records


def adsorb_on_supported_cluster(
    structure: Any,
    adsorbate_template: Any,
    *,
    anchor_index: int | None = None,
    orientation_vector: Sequence[float] | None = None,
    required_site_classes: Mapping[str, int] | Sequence[str] | None = None,
    max_candidates: int | None = None,
    bond_length_angstrom: float = 1.8,
    coordination_cutoff_angstrom: float = 3.2,
    interface_height_angstrom: float = 2.6,
    interface_contact_angstrom: float = 2.8,
    top_height_tolerance_angstrom: float = 1.0,
    edge_max_coordination: int = 5,
    collision_scale: float = 0.65,
    minimum_separation_angstrom: float = 0.0,
    maximum_normal_lift_angstrom: float = 0.5,
    normal_lift_step_angstrom: float = 0.1,
) -> AdsorptionBuildResult:
    """Place a caller-supplied adsorbate template at geometry-classified sites.

    All placements are returned as independent structures.  Required site
    classes are enforced both before selection and after collision rejection.
    """
    atoms = _require_atoms(structure, "structure")
    roles = _role_values(atoms)
    if "support" not in set(roles) or "cluster" not in set(roles):
        raise ValueError("structure role array must identify both 'support' and 'cluster' atoms")
    if any(atoms.pbc):
        raise ValueError("adsorb_on_supported_cluster accepts non-periodic structures only")
    if not math.isfinite(float(bond_length_angstrom)) or float(bond_length_angstrom) <= 0.0:
        raise ValueError("bond_length_angstrom must be finite and positive")
    if not 0.0 < float(collision_scale) <= 2.0:
        raise ValueError("collision_scale must be in (0, 2]")
    if not math.isfinite(float(minimum_separation_angstrom)) or float(minimum_separation_angstrom) < 0.0:
        raise ValueError("minimum_separation_angstrom must be finite and non-negative")
    if not math.isfinite(float(maximum_normal_lift_angstrom)) or float(maximum_normal_lift_angstrom) < 0.0:
        raise ValueError("maximum_normal_lift_angstrom must be finite and non-negative")
    if not math.isfinite(float(normal_lift_step_angstrom)) or float(normal_lift_step_angstrom) <= 0.0:
        raise ValueError("normal_lift_step_angstrom must be finite and positive")
    required = _required_class_counts(required_site_classes)
    records = classify_cluster_sites(
        atoms,
        coordination_cutoff_angstrom=coordination_cutoff_angstrom,
        interface_height_angstrom=interface_height_angstrom,
        interface_contact_angstrom=interface_contact_angstrom,
        top_height_tolerance_angstrom=top_height_tolerance_angstrom,
        edge_max_coordination=edge_max_coordination,
    )
    by_class: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        by_class.setdefault(record["site_class"], []).append(record)
    for site_class, count in required.items():
        available = len(by_class.get(site_class, []))
        if available < count:
            raise ValueError(
                f"required site class {site_class!r} needs {count} candidates; only {available} classified"
            )
    if max_candidates is not None:
        if isinstance(max_candidates, bool) or not isinstance(max_candidates, int) or max_candidates < 1:
            raise ValueError("max_candidates must be a positive integer")
        if max_candidates < sum(required.values()):
            raise ValueError("max_candidates cannot satisfy required_site_classes")

    symbols, template_positions, template_anchor, template_orientation = _template_data(
        adsorbate_template, anchor_index=anchor_index, orientation_vector=orientation_vector
    )
    from ase.data import atomic_numbers
    # Validate symbols before candidate generation.
    try:
        [atomic_numbers[symbol] for symbol in symbols]
    except KeyError as exc:
        raise ValueError(f"unknown template element symbol: {exc.args[0]}") from exc

    selected: list[dict[str, Any]] = []
    for site_class, count in required.items():
        rows = sorted(
            by_class.get(site_class, []),
            key=lambda row: (
                -row["height_angstrom"] if site_class == "top" else row["coordination_number"],
                row["atom_index"],
            ),
        )
        selected.extend(rows[:count])
    selected_indices = {row["atom_index"] for row in selected}
    remainder = [row for row in records if row["atom_index"] not in selected_indices]
    remainder.sort(key=lambda row: (
        -row["height_angstrom"], row["coordination_number"], row["atom_index"]
    ))
    selected.extend(remainder)
    if max_candidates is not None:
        selected = selected[:max_candidates]

    # Reuse the same top-layer-calibrated normal used by site classification.
    support_ids = np.flatnonzero(roles == "support")
    support = np.asarray(atoms.positions[support_ids], dtype=float)
    cluster_positions = np.asarray(atoms.positions[roles == "cluster"], dtype=float)
    normal, _ = _support_surface_normal(support, cluster_positions)
    cluster_center = cluster_positions.mean(axis=0)
    azimuth_sample_count = 24
    tilt_angles_degrees = (0.0, 15.0, 30.0, 45.0, 60.0, 75.0)
    anchored_template = template_positions - template_positions[template_anchor]
    candidates: list[AdsorptionCandidate] = []
    successful_counts = {name: 0 for name in required}
    # Edge sites on finite clusters have a local outward direction in
    # addition to the support normal. Offset their anchor along the normalized
    # sum of the support normal and the site's in-plane radial direction from
    # the cluster centroid. The offset length remains exactly the declared
    # bond length; top/terrace sites continue to use the support normal.
    # Search a deterministic orientation cone around each site's outward
    # anchor direction. Every candidate still passes the same collision gate.
    for record in selected:
        site_index = record["atom_index"]
        anchor_direction = normal.copy()
        if record["site_class"] == "edge":
            radial = np.asarray(atoms.positions[site_index], dtype=float) - cluster_center
            radial -= normal * float(np.dot(radial, normal))
            if float(np.linalg.norm(radial)) > 1.0e-10:
                anchor_direction = _normalise(normal + _normalise(radial, "edge radial outward direction"), "edge anchor direction")
        anchor_position = (
            np.asarray(atoms.positions[site_index], dtype=float)
            + anchor_direction * float(bond_length_angstrom)
        )
        tangent_reference = np.asarray([1.0, 0.0, 0.0])
        if abs(float(np.dot(tangent_reference, anchor_direction))) > 0.9:
            tangent_reference = np.asarray([0.0, 1.0, 0.0])
        tangent_u = _normalise(
            tangent_reference - anchor_direction * float(np.dot(tangent_reference, anchor_direction)),
            "adsorption orientation tangent",
        )
        tangent_v = _normalise(np.cross(anchor_direction, tangent_u), "adsorption orientation binormal")
        fragment_type = _ase_atoms_type()
        placed_positions = None
        chosen_normal_lift = 0.0
        lift_count = int(math.floor(float(maximum_normal_lift_angstrom) / float(normal_lift_step_angstrom) + 1.0e-9))
        lift_values = [round(i * float(normal_lift_step_angstrom), 10) for i in range(lift_count + 1)]
        if not lift_values or lift_values[-1] < float(maximum_normal_lift_angstrom) - 1.0e-9:
            lift_values.append(float(maximum_normal_lift_angstrom))
        for tilt_degrees in tilt_angles_degrees:
            azimuth_count = 1 if tilt_degrees == 0.0 else azimuth_sample_count
            for sample_index in range(azimuth_count):
                azimuth = 2.0 * math.pi * sample_index / azimuth_count
                lateral = tangent_u * math.cos(azimuth) + tangent_v * math.sin(azimuth)
                tilt = math.radians(tilt_degrees)
                target_orientation = _normalise(
                    anchor_direction * math.cos(tilt) + lateral * math.sin(tilt),
                    "adsorption target orientation",
                )
                rotation = _rotation_between(template_orientation, target_orientation)
                for normal_lift in lift_values:
                    trial_positions = anchored_template @ rotation.T + anchor_position + anchor_direction * normal_lift
                    margins = _collision_margins(
                        atoms, symbols, trial_positions,
                        collision_scale=float(collision_scale),
                        minimum_separation_angstrom=float(minimum_separation_angstrom),
                    )
                    if not margins.size or float(margins.min()) >= -1.0e-8:
                        placed_positions = trial_positions
                        chosen_normal_lift = float(normal_lift)
                        break
                if placed_positions is not None:
                    break
            if placed_positions is not None:
                break
        if placed_positions is None:
            continue
        fragment = fragment_type(symbols=symbols, positions=placed_positions, cell=atoms.cell, pbc=atoms.pbc)
        combined = atoms.copy()
        combined += fragment
        combined_roles = np.concatenate([roles, np.full(len(fragment), "adsorbate", dtype="U16")])
        combined.set_array("role", combined_roles)
        prior_mask = (
            np.asarray(atoms.get_array("adsorbate_mask"), dtype=bool)
            if "adsorbate_mask" in atoms.arrays else roles == "adsorbate"
        )
        combined.set_array(
            "adsorbate_mask",
            np.concatenate([prior_mask, np.ones(len(fragment), dtype=bool)]),
        )
        if not np.array_equal(np.asarray(combined.positions[:len(atoms)]), np.asarray(atoms.positions)):
            raise RuntimeError("adsorption placement modified source Cartesian coordinates")
        candidates.append(AdsorptionCandidate(
            site_index=int(site_index),
            site_class=str(record["site_class"]),
            height_angstrom=float(record["height_angstrom"]),
            coordination_number=int(record["coordination_number"]),
            atoms=combined,
            normal_lift_angstrom=chosen_normal_lift,
        ))
        if record["site_class"] in successful_counts:
            successful_counts[record["site_class"]] += 1

    for site_class, count in required.items():
        if successful_counts.get(site_class, 0) < count:
            raise ValueError(
                f"collision filtering left fewer than {count} required {site_class!r} placements"
            )
    if not candidates:
        raise ValueError("no collision-free adsorption placements were generated")
    return AdsorptionBuildResult(
        candidates=tuple(candidates),
        site_records=tuple(dict(item) for item in records),
        required_site_classes=required,
    )


@dataclass(frozen=True)
class AdsorbateVariantResult:
    """One derivatised optimized structure and its updated adsorbate index mask."""

    atoms: Any
    adsorbate_indices: tuple[int, ...]
    adsorbate_mask: tuple[bool, ...]
    target_index: int
    addition_direction: tuple[float, float, float]


def _target_index(atoms: Any, target_atom: int | str) -> int:
    if isinstance(target_atom, bool):
        raise ValueError("target_atom cannot be boolean")
    if isinstance(target_atom, (int, np.integer)):
        index = int(target_atom)
    elif isinstance(target_atom, str) and target_atom.strip():
        labels = None
        for name in ("atom_label", "label", "atom_id"):
            if name in atoms.arrays:
                labels = np.asarray(atoms.get_array(name)).astype(str)
                break
        if labels is None:
            raise ValueError("string target_atom requires an atom_label, label or atom_id array")
        matches = np.flatnonzero(labels == target_atom)
        if len(matches) != 1:
            raise ValueError(f"target label {target_atom!r} must match exactly one atom")
        index = int(matches[0])
    else:
        raise ValueError("target_atom must be an integer index or non-empty label")
    if not 0 <= index < len(atoms):
        raise IndexError("target_atom index is outside the structure")
    return index


def _direction_candidates(
    axis: np.ndarray | None,
    bond_angle_degrees: float,
    count: int,
) -> list[np.ndarray]:
    if axis is None:
        # Deterministic Fibonacci sphere for an unreferenced local environment.
        golden = math.pi * (3.0 - math.sqrt(5.0))
        result = []
        for index in range(count):
            z = 1.0 - 2.0 * (index + 0.5) / count
            radius = math.sqrt(max(0.0, 1.0 - z * z))
            phi = golden * index
            result.append(np.array([radius * math.cos(phi), radius * math.sin(phi), z]))
        return result
    axis = _normalise(axis, "local reference axis")
    trial = np.array([1.0, 0.0, 0.0])
    if abs(float(np.dot(axis, trial))) > 0.85:
        trial = np.array([0.0, 1.0, 0.0])
    first = _normalise(np.cross(axis, trial), "local azimuth basis")
    second = np.cross(axis, first)
    angle = math.radians(float(bond_angle_degrees))
    return [
        math.cos(angle) * axis
        + math.sin(angle) * (math.cos(2.0 * math.pi * i / count) * first
                             + math.sin(2.0 * math.pi * i / count) * second)
        for i in range(count)
    ]


def derive_adsorbate_variant(
    optimized_structure: Any,
    adsorbate_indices: Sequence[int],
    target_atom: int | str,
    functional_group: Any,
    *,
    anchor_index: int | None = None,
    orientation_vector: Sequence[float] | None = None,
    bond_length_angstrom: float = 1.1,
    bond_angle_degrees: float = 109.5,
    reference_atom_index: int | None = None,
    local_environment_cutoff_angstrom: float = 2.4,
    direction_samples: int = 96,
    collision_scale: float = 0.72,
    minimum_separation_angstrom: float = 0.65,
) -> AdsorbateVariantResult:
    """Add a caller-supplied group without moving any atom in the optimized parent.

    A reference atom constrains the initialized bond angle.  Otherwise, nearby
    adsorbate atoms define the local reference axis; when no local axis exists,
    a deterministic full-sphere search selects the most open direction.
    """
    atoms = _require_atoms(optimized_structure, "optimized_structure")
    roles = _role_values(atoms)
    indices = sorted(set(int(item) for item in adsorbate_indices))
    if not indices or any(item < 0 or item >= len(atoms) for item in indices):
        raise ValueError("adsorbate_indices must be a non-empty set of valid atom indices")
    if any(roles[item] != "adsorbate" for item in indices):
        raise ValueError("adsorbate_indices must refer only to atoms tagged role='adsorbate'")
    target = _target_index(atoms, target_atom)
    if target not in indices:
        raise ValueError("target_atom must be included in adsorbate_indices")
    if not math.isfinite(float(bond_length_angstrom)) or float(bond_length_angstrom) <= 0.0:
        raise ValueError("bond_length_angstrom must be finite and positive")
    if not math.isfinite(float(bond_angle_degrees)) or not 0.0 <= float(bond_angle_degrees) <= 180.0:
        raise ValueError("bond_angle_degrees must be between 0 and 180")
    if isinstance(direction_samples, bool) or not isinstance(direction_samples, int) or direction_samples < 12:
        raise ValueError("direction_samples must be an integer >= 12")
    if local_environment_cutoff_angstrom <= 0.0 or collision_scale <= 0.0 or minimum_separation_angstrom <= 0.0:
        raise ValueError("local-environment and collision thresholds must be positive")

    symbols, template_positions, template_anchor, template_orientation = _template_data(
        functional_group, anchor_index=anchor_index, orientation_vector=orientation_vector
    )
    from ase.data import atomic_numbers
    try:
        [atomic_numbers[symbol] for symbol in symbols]
    except KeyError as exc:
        raise ValueError(f"unknown functional-group element symbol: {exc.args[0]}") from exc

    target_position = np.asarray(atoms.positions[target], dtype=float)
    axis = None
    if reference_atom_index is not None:
        ref = int(reference_atom_index)
        if ref < 0 or ref >= len(atoms) or ref == target:
            raise ValueError("reference_atom_index must identify another atom in the parent structure")
        axis = np.asarray(atoms.positions[ref], dtype=float) - target_position
    else:
        adsorbate_positions = np.asarray(atoms.positions[indices], dtype=float)
        vectors = adsorbate_positions - target_position
        distances = np.linalg.norm(vectors, axis=1)
        neighbours = vectors[(distances > 1.0e-8) & (distances <= float(local_environment_cutoff_angstrom))]
        if len(neighbours):
            axis_sum = neighbours.sum(axis=0)
            if np.linalg.norm(axis_sum) > 1.0e-8:
                axis = axis_sum

    directions = _direction_candidates(axis, float(bond_angle_degrees), int(direction_samples))
    best: tuple[float, int, np.ndarray, np.ndarray] | None = None
    for order, direction in enumerate(directions):
        anchor_position = target_position + direction * float(bond_length_angstrom)
        rotation = _rotation_between(template_orientation, direction)
        placed = (template_positions - template_positions[template_anchor]) @ rotation.T + anchor_position
        margins = _collision_margins(
            atoms, symbols, placed,
            collision_scale=float(collision_scale),
            minimum_separation_angstrom=float(minimum_separation_angstrom),
        )
        minimum_margin = float(margins.min()) if margins.size else math.inf
        # Maximise the worst pair clearance; deterministic order breaks ties.
        candidate = (minimum_margin, -order, direction, placed)
        if best is None or candidate[:2] > best[:2]:
            best = candidate
    if best is None or best[0] < -1.0e-8:
        raise ValueError("no collision-free local direction exists for the requested derivation")

    direction = np.asarray(best[2], dtype=float)
    placed_positions = np.asarray(best[3], dtype=float)
    fragment_type = _ase_atoms_type()
    fragment = fragment_type(symbols=symbols, positions=placed_positions, cell=atoms.cell, pbc=atoms.pbc)
    result_atoms = atoms.copy()
    original_positions = np.asarray(atoms.positions).copy()
    result_atoms += fragment
    result_atoms.set_array(
        "role",
        np.concatenate([roles, np.full(len(fragment), "adsorbate", dtype="U16")]),
    )
    old_mask = (
        np.asarray(atoms.get_array("adsorbate_mask"), dtype=bool)
        if "adsorbate_mask" in atoms.arrays else np.isin(np.arange(len(atoms)), indices)
    )
    new_mask = np.concatenate([old_mask, np.ones(len(fragment), dtype=bool)])
    result_atoms.set_array("adsorbate_mask", new_mask)
    if not np.array_equal(np.asarray(result_atoms.positions[:len(atoms)]), original_positions):
        raise RuntimeError("derive_adsorbate_variant modified optimized parent coordinates")
    updated_indices = tuple(int(item) for item in np.flatnonzero(new_mask))
    return AdsorbateVariantResult(
        atoms=result_atoms,
        adsorbate_indices=updated_indices,
        adsorbate_mask=tuple(bool(item) for item in new_mask),
        target_index=target,
        addition_direction=tuple(float(item) for item in direction),
    )


@dataclass(frozen=True)
class FragmentSlice:
    """A Cartesian-exact fragment plus its frozen-grid CP2K input contract."""

    fragment_id: str
    source_indices: tuple[int, ...]
    atoms: Any
    cp2k_input_contract: dict[str, Any]


def _grid_lock(cell: np.ndarray, grid_parameters: Mapping[str, Any]) -> str:
    required_keys = (
        any(key in grid_parameters for key in ("cutoff", "cutoff_ry")),
        any(key in grid_parameters for key in ("relative_cutoff", "relative_cutoff_ry")),
    )
    if not all(required_keys):
        raise ValueError("grid_parameters must explicitly include cutoff and relative_cutoff")
    payload = {
        "cell_angstrom": np.asarray(cell, dtype=float).tolist(),
        "grid_parameters": dict(grid_parameters),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def slice_fragments_fixed_grid(
    structure: Any,
    *,
    group_by: str | None = None,
    grid_parameters: Mapping[str, Any],
    include_groups: Sequence[str] | None = None,
    cell_angstrom: Sequence[float] | Sequence[Sequence[float]] | None = None,
) -> dict[str, FragmentSlice]:
    """Split by fragment label and apply one explicit fixed cell/MGRID contract.

    cell_angstrom may be three orthorhombic lengths or a 3x3 cell matrix.
    Changing the cell never scales or translates source Cartesian coordinates.
    Non-periodic source coordinates must already lie inside the requested cell;
    this function never recenters atoms to make them fit.
    """
    atoms = _require_atoms(structure, "structure")
    if not isinstance(grid_parameters, Mapping) or not grid_parameters:
        raise ValueError("grid_parameters must be a non-empty mapping")
    if group_by is None:
        group_by = "fragment_id" if "fragment_id" in atoms.arrays else "role"
    if group_by not in {"fragment_id", "role"}:
        raise ValueError("group_by must be 'fragment_id' or 'role'")
    if group_by not in atoms.arrays:
        raise ValueError(f"structure requires per-atom {group_by!r} labels")
    labels = np.asarray(atoms.get_array(group_by)).astype(str)
    if labels.shape != (len(atoms),) or any(not item.strip() for item in labels):
        raise ValueError(f"every atom must carry a non-empty {group_by!r} label")
    selected = set(str(item) for item in include_groups) if include_groups is not None else None

    if cell_angstrom is None:
        cell = np.asarray(atoms.cell.array, dtype=float).copy()
    else:
        requested_cell = np.asarray(cell_angstrom, dtype=float)
        if requested_cell.shape == (3,):
            cell = np.diag(requested_cell)
        elif requested_cell.shape == (3, 3):
            cell = requested_cell.copy()
        else:
            raise ValueError("cell_angstrom must be three lengths or a 3x3 cell matrix")
        if not np.isfinite(cell).all() or abs(float(np.linalg.det(cell))) <= 1.0e-10:
            raise ValueError("cell_angstrom must be a finite, non-singular cell")
    grid_lock = _grid_lock(cell, grid_parameters)
    original_positions = np.asarray(atoms.positions, dtype=float).copy()
    if not np.isfinite(original_positions).all():
        raise ValueError("source Cartesian coordinates must be finite")
    if cell_angstrom is not None and not bool(np.asarray(atoms.pbc, dtype=bool).any()) and len(original_positions):
        fractional = original_positions @ np.linalg.inv(cell)
        if np.any(fractional < -1.0e-8) or np.any(fractional > 1.0 + 1.0e-8):
            raise ValueError(
                "source Cartesian coordinates do not fit the requested non-periodic cell; "
                "translate/construct the source geometry before fixed-grid slicing"
            )

    fragments: dict[str, FragmentSlice] = {}
    for group_id in sorted(set(labels.tolist())):
        if selected is not None and group_id not in selected:
            continue
        indices = np.flatnonzero(labels == group_id)
        fragment = atoms[indices].copy()
        if not np.array_equal(np.asarray(fragment.positions), original_positions[indices]):
            raise RuntimeError(f"fragment {group_id!r} changed Cartesian coordinates during slicing")
        fragment.set_cell(cell, scale_atoms=False)
        fragment.set_pbc(atoms.pbc)
        if not np.array_equal(np.asarray(fragment.positions), original_positions[indices]):
            raise RuntimeError(f"fragment {group_id!r} changed source Cartesian coordinates while applying cell")
        if not np.array_equal(np.asarray(fragment.cell.array), cell):
            raise RuntimeError(f"fragment {group_id!r} did not adopt the requested fixed cell")
        contract = {
            "schema_version": "cp2k_fixed_grid_fragment/1.0.0",
            "center_coordinates": False,
            "cell_angstrom": cell.tolist(),
            "mgrid_parameters": dict(grid_parameters),
            "grid_lock_sha256": grid_lock,
            "coordinate_origin_policy": "PRESERVE_SOURCE_CARTESIAN_ORIGIN",
            "source_coordinate_linf_angstrom": 0.0,
            "source_atom_indices": indices.tolist(),
        }
        fragments[group_id] = FragmentSlice(
            fragment_id=group_id,
            source_indices=tuple(int(item) for item in indices),
            atoms=fragment,
            cp2k_input_contract=contract,
        )
    if selected is not None and selected.difference(fragments):
        raise ValueError(f"requested groups are absent from {group_by}: {sorted(selected.difference(fragments))}")
    if not fragments:
        raise ValueError("fragment slicing produced no groups")
    return fragments


def export_sub_hessian_mask(
    structure: Any,
    *,
    adsorbate_role: str = "adsorbate",
    output_path: str | Path | None = None,
) -> dict[str, Any]:
    """Export 0-based variable indices and a True-means-frozen atom mask."""
    atoms = _require_atoms(structure, "structure")
    roles = _role_values(atoms)
    if not isinstance(adsorbate_role, str) or not adsorbate_role.strip():
        raise ValueError("adsorbate_role must be a non-empty role label")
    variable = np.flatnonzero(roles == adsorbate_role)
    if len(variable) == 0:
        raise ValueError(f"no atoms carry variable role {adsorbate_role!r}")
    variable_set = set(int(item) for item in variable)
    frozen = [index not in variable_set for index in range(len(atoms))]
    variable_indices = [int(item) for item in variable]
    frozen_indices = [index for index, is_frozen in enumerate(frozen) if is_frozen]
    payload = {
        "schema_version": "sub_hessian_atom_mask/1.0.0",
        "index_base": 0,
        "atom_count": len(atoms),
        "variable_role": adsorbate_role,
        "variable_atom_indices": variable_indices,
        "frozen_atom_mask": frozen,
        "frozen_atom_indices": frozen_indices,
        "variable_atom_mask": [not item for item in frozen],
        "ase_vibrations": {"indices": variable_indices},
        "cp2k_energy_force": {
            "active_atom_indices": variable_indices,
            "frozen_atom_indices": frozen_indices,
            "mask_semantics": "True means frozen; indices are zero-based",
        },
    }
    if output_path is not None:
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n",
            encoding="utf-8",
        )
    return payload


__all__ = [
    "AdsorptionBuildResult",
    "AdsorptionCandidate",
    "AdsorbateVariantResult",
    "FragmentSlice",
    "adsorb_on_supported_cluster",
    "classify_cluster_sites",
    "derive_adsorbate_variant",
    "export_sub_hessian_mask",
    "slice_fragments_fixed_grid",
]
