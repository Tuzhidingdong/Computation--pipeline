"""Generic coordination-chemistry construction and lightweight relaxation.

This module is a **pre-construction** layer: it builds chemically sensible 3D
fragments and coordination geometries before any hard gate is applied. It
contains no molecule, composition, project or job identifier; every geometry is
derived from caller-supplied elements, SMILES, donor declarations and
coordinates.

All helpers are deterministic (an explicit seed controls every perturbation)
and degrade gracefully when optional force-field backends are unavailable.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any

# Generic periodic-table data used only for distance heuristics. These are
# element properties, never system/composition declarations.
COVALENT_RADII: dict[str, float] = {
    "H": 0.31, "B": 0.84, "C": 0.76, "N": 0.71, "O": 0.66, "F": 0.57,
    "Si": 1.11, "P": 1.07, "S": 1.05, "Cl": 1.02, "Br": 1.20, "I": 1.39,
    "Li": 1.28, "Be": 0.96, "Na": 1.66, "Mg": 1.41, "Al": 1.21, "K": 2.03,
    "Ca": 1.76, "Sc": 1.70, "Ti": 1.60, "V": 1.53, "Cr": 1.39, "Mn": 1.39,
    "Fe": 1.32, "Co": 1.26, "Ni": 1.24, "Cu": 1.32, "Zn": 1.22, "Ga": 1.22,
    "Rb": 2.20, "Sr": 1.95, "Y": 1.90, "Zr": 1.75, "Nb": 1.64, "Mo": 1.54,
    "Tc": 1.47, "Ru": 1.46, "Rh": 1.42, "Pd": 1.39, "Ag": 1.45, "Cd": 1.44,
    "In": 1.42, "Sn": 1.39, "Sb": 1.39, "Te": 1.38, "Cs": 2.44, "Ba": 2.15,
    "La": 2.07, "Hf": 1.75, "Ta": 1.70, "W": 1.62, "Re": 1.51, "Os": 1.44,
    "Ir": 1.41, "Pt": 1.36, "Au": 1.36, "Hg": 1.32, "Tl": 1.46, "Pb": 1.46,
    "Bi": 1.48, "Th": 2.18, "U": 2.06,
}
METAL_ELEMENTS = frozenset(
    "Li Be Na Mg Al K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Ga Rb Sr Y Zr Nb Mo "
    "Tc Ru Rh Pd Ag Cd In Sn Cs Ba La Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Th U".split()
)
DONOR_ELEMENTS = frozenset("N O S P Se F Cl Br I".split())

# VSEPR ideal donor counts for the supported mononuclear polyhedra.
COORDINATION_GEOMETRIES: dict[str, int] = {
    "linear": 2,
    "trigonal_planar": 3,
    "tetrahedral": 4,
    "square_planar": 4,
    "square_pyramidal": 5,
    "octahedral": 6,
}

DEFAULT_DONOR_SMARTS = "[O,N,S,P,Se,F,Cl,Br,I]"
_RELAX_BACKENDS: dict[str, Callable[..., dict[str, Any]]] = {}


class ChemicalCommonsenseError(ValueError):
    """Raised when a generic construction input is malformed or unusable."""


def _vector(value: Any, *, label: str = "coordinate") -> tuple[float, float, float]:
    if isinstance(value, Mapping):
        raw = (value.get("x"), value.get("y"), value.get("z"))
    else:
        raw = tuple(value)  # type: ignore[arg-type]
    if len(raw) != 3:
        raise ChemicalCommonsenseError(f"{label} must have exactly three components")
    numbers: list[float] = []
    for item in raw:
        try:
            number = float(item)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ChemicalCommonsenseError(f"{label} components must be finite numbers") from exc
        if not math.isfinite(number):
            raise ChemicalCommonsenseError(f"{label} components must be finite numbers")
        numbers.append(number)
    return numbers[0], numbers[1], numbers[2]


def _subtract(a: Sequence[float], b: Sequence[float]) -> tuple[float, float, float]:
    return a[0] - b[0], a[1] - b[1], a[2] - b[2]


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Sequence[float], b: Sequence[float]) -> tuple[float, float, float]:
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _norm(a: Sequence[float]) -> float:
    return math.sqrt(_dot(a, a))


def _unit(a: Sequence[float]) -> tuple[float, float, float]:
    length = _norm(a)
    if length < 1e-12:
        raise ChemicalCommonsenseError("degenerate direction vector")
    return a[0] / length, a[1] / length, a[2] / length


def distance(a: Sequence[float], b: Sequence[float]) -> float:
    """Return the Euclidean distance between two 3D points."""
    return _norm(_subtract(a, b))


def bond_angle_degrees(a: Sequence[float], b: Sequence[float],
                       c: Sequence[float]) -> float:
    """Return the A-B-C angle in degrees (vertex at ``b``)."""
    ba = _subtract(a, b)
    bc = _subtract(c, b)
    denominator = _norm(ba) * _norm(bc)
    if denominator < 1e-12:
        raise ChemicalCommonsenseError("bond angle has a zero-length arm")
    cosine = max(-1.0, min(1.0, _dot(ba, bc) / denominator))
    return math.degrees(math.acos(cosine))


def covalent_radius(element: Any) -> float:
    """Generic covalent radius in Angstrom, with a conservative fallback."""
    return COVALENT_RADII.get(str(element or "").strip().capitalize(), 0.77)


def is_metal(element: Any) -> bool:
    return str(element or "").strip().capitalize() in METAL_ELEMENTS


def molecular_span(coords: Sequence[Any]) -> dict[str, float]:
    """Return the min/max and span of a coordinate cloud on each axis."""
    points = [_vector(point, label="coordinate") for point in coords]
    if not points:
        raise ChemicalCommonsenseError("at least one coordinate is required")
    mins = [min(point[axis] for point in points) for axis in range(3)]
    maxs = [max(point[axis] for point in points) for axis in range(3)]
    spans = [maxs[axis] - mins[axis] for axis in range(3)]
    return {
        "x_min": mins[0], "x_max": maxs[0], "x_span": spans[0],
        "y_min": mins[1], "y_max": maxs[1], "y_span": spans[1],
        "z_min": mins[2], "z_max": maxs[2], "z_span": spans[2],
        "d_max": max(spans),
    }


def _rotation_from_to(source: Sequence[float], target: Sequence[float]) -> list[list[float]]:
    """Rodrigues rotation matrix mapping unit ``source`` onto unit ``target``."""
    s = _unit(source)
    t = _unit(target)
    axis = _cross(s, t)
    cosine = _dot(s, t)
    sine = _norm(axis)
    if sine < 1e-12:
        if cosine > 0:
            return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
        # 180-degree flip: choose any perpendicular axis.
        helper = (1.0, 0.0, 0.0) if abs(s[0]) < 0.9 else (0.0, 1.0, 0.0)
        axis = _unit(_cross(s, helper))
        sine = 0.0
        cosine = -1.0
    else:
        axis = _unit(axis)
    kx, ky, kz = axis
    skew = [[0.0, -kz, ky], [kz, 0.0, -kx], [-ky, kx, 0.0]]
    result = [[float(i == j) for j in range(3)] for i in range(3)]
    for i in range(3):
        for j in range(3):
            skew_skew = sum(skew[i][k] * skew[k][j] for k in range(3))
            result[i][j] += sine * skew[i][j] + (1.0 - cosine) * skew_skew
    return result


def _apply_rotation(rotation: Sequence[Sequence[float]], vector: Sequence[float]) -> tuple[float, float, float]:
    return tuple(sum(rotation[i][j] * vector[j] for j in range(3)) for i in range(3))  # type: ignore[return-value]


def _rigid_transform(source: Sequence[Sequence[float]],
                     target: Sequence[Sequence[float]]) -> Callable[[Sequence[float]], tuple[float, float, float]]:
    """Return a rigid map of source donor points onto target donor points."""
    if len(source) != len(target) or not source:
        raise ChemicalCommonsenseError("donor/target point counts differ")
    source_center = tuple(sum(point[axis] for point in source) / len(source) for axis in range(3))
    target_center = tuple(sum(point[axis] for point in target) / len(target) for axis in range(3))
    if len(source) == 1:
        shift = _subtract(target_center, source_center)
        return lambda point: tuple(point[axis] + shift[axis] for axis in range(3))  # type: ignore[return-value]
    if len(source) == 2:
        rotation = _rotation_from_to(
            _subtract(source[1], source[0]), _subtract(target[1], target[0])
        )
    else:
        import numpy as np
        src = np.asarray(source, dtype=float)
        tgt = np.asarray(target, dtype=float)
        a = src - src.mean(axis=0)
        b = tgt - tgt.mean(axis=0)
        u, _, vt = np.linalg.svd(a.T @ b)
        sign = 1.0 if np.linalg.det(vt.T @ u.T) >= 0 else -1.0
        correction = np.diag([1.0, 1.0, sign])
        rotation_matrix = vt.T @ correction @ u.T
        rotation = rotation_matrix.tolist()
    def transform(point: Sequence[float]) -> tuple[float, float, float]:
        relative = _subtract(point, source_center)
        rotated = _apply_rotation(rotation, relative)
        return tuple(target_center[axis] + rotated[axis] for axis in range(3))  # type: ignore[return-value]
    return transform


def _rng(seed: Any) -> Any:
    import numpy as np
    return np.random.default_rng(int(seed) & 0xFFFFFFFF)


def _perturb(coords: list[tuple[float, float, float]], amplitude: float,
             seed: Any) -> list[tuple[float, float, float]]:
    if amplitude <= 0:
        return list(coords)
    generator = _rng(seed)
    deltas = generator.uniform(-amplitude, amplitude, size=(len(coords), 3))
    return [
        (point[0] + float(deltas[index][0]),
         point[1] + float(deltas[index][1]),
         point[2] + float(deltas[index][2]))
        for index, point in enumerate(coords)
    ]


def embed_ligand_3d(smiles: str, *, donor_smarts: str | None = None,
                    donor_indices: Sequence[int] | None = None,
                    forcefield: str = "uff", random_seed: int = 20261208,
                    max_attempts: int = 40, optimize: bool = True) -> dict[str, Any]:
    """Embed a caller-supplied ligand SMILES with RDKit ETKDGv3.

    Using a real 3D embedding instead of hand-placed coordinates gives sp3
    donors their natural VSEPR angles (an X-O-H hydroxyl is about 109 degrees,
    not a 180-degree linear saddle point). No specific molecule is assumed.
    """
    if not isinstance(smiles, str) or not smiles.strip():
        raise ChemicalCommonsenseError("a non-empty ligand SMILES is required")
    try:
        from rdkit import Chem
        from rdkit.Chem import AllChem
    except ImportError as exc:  # pragma: no cover - CI declares RDKit
        raise ChemicalCommonsenseError("RDKit is required for 3D ligand embedding") from exc
    mol = Chem.MolFromSmiles(smiles.strip())
    if mol is None:
        raise ChemicalCommonsenseError("RDKit could not parse the ligand SMILES")
    embedded = Chem.AddHs(mol)
    params = AllChem.ETKDGv3()
    params.randomSeed = int(random_seed) & 0xFFFFFFFF
    # RDKit renamed this field across releases; accept either spelling.
    if hasattr(params, "maxAttempts"):
        params.maxAttempts = int(max_attempts)
    elif hasattr(params, "maxIterations"):
        params.maxIterations = int(max_attempts)
    params.useRandomCoords = False
    result = AllChem.EmbedMolecule(embedded, params)
    if result < 0:
        params.useRandomCoords = True
        result = AllChem.EmbedMolecule(embedded, params)
    if result < 0:
        raise ChemicalCommonsenseError("RDKit ETKDGv3 could not embed the ligand")
    method = "etkdgv3"
    if optimize:
        field = str(forcefield or "uff").strip().lower()
        if field in {"mmff", "mmff94", "mmff94s"}:
            try:
                AllChem.MMFFOptimizeMolecule(embedded, maxIters=300)
                method = "etkdgv3+mmff94"
            except (ValueError, RuntimeError):
                AllChem.UFFOptimizeMolecule(embedded, maxIters=300)
                method = "etkdgv3+uff-fallback"
        else:
            AllChem.UFFOptimizeMolecule(embedded, maxIters=300)
            method = "etkdgv3+uff"
    conformer = embedded.GetConformer()
    coords = [
        (float(conformer.GetAtomPosition(index).x),
         float(conformer.GetAtomPosition(index).y),
         float(conformer.GetAtomPosition(index).z))
        for index in range(embedded.GetNumAtoms())
    ]
    bonds = [
        (bond.GetBeginAtomIdx(), bond.GetEndAtomIdx())
        for bond in embedded.GetBonds()
    ]
    if donor_indices is not None:
        donors = sorted({int(index) for index in donor_indices})
        donor_source = "caller"
    else:
        pattern = Chem.MolFromSmarts(donor_smarts or DEFAULT_DONOR_SMARTS)
        if pattern is None:
            raise ChemicalCommonsenseError("donor SMARTS pattern is invalid")
        donors = sorted({index for match in embedded.GetSubstructMatches(pattern) for index in match})
        donor_source = "smarts"
    if not donors:
        raise ChemicalCommonsenseError("no donor atom was found in the ligand")
    if any(index < 0 or index >= len(coords) for index in donors):
        raise ChemicalCommonsenseError("donor index is outside the embedded ligand")
    ligand = {
        "schema_version": "1.0.0", "smiles": smiles.strip(),
        "symbols": [atom.GetSymbol() for atom in embedded.GetAtoms()],
        "coords": coords, "bonds": bonds,
        "donor_indices": donors, "donor_source": donor_source,
        "hydroxyl_angles_deg": hydroxyl_angles(
            [atom.GetSymbol() for atom in embedded.GetAtoms()], coords, bonds
        ),
        "embedding_method": method, "random_seed": int(random_seed),
        "hydrogen_atoms_added": embedded.GetNumAtoms() - mol.GetNumAtoms(),
    }
    return ligand


def hydroxyl_angles(symbols: Sequence[Any], coords: Sequence[Any],
                    bonds: Sequence[Any] | None = None) -> list[dict[str, Any]]:
    """List every X-O-H angle, derived from bonds or covalent-distance heuristics."""
    elements = [str(symbol).strip().capitalize() for symbol in symbols]
    points = [_vector(point, label="coordinate") for point in coords]
    neighbors: list[set[int]] = [set() for _ in elements]
    if bonds is not None:
        for pair in bonds:
            if len(pair) < 2:
                continue
            first, second = int(pair[0]), int(pair[1])
            if 0 <= first < len(elements) and 0 <= second < len(elements) and first != second:
                neighbors[first].add(second)
                neighbors[second].add(first)
    else:
        for first in range(len(elements)):
            for second in range(first + 1, len(elements)):
                limit = (covalent_radius(elements[first]) + covalent_radius(elements[second])) * 1.25
                if distance(points[first], points[second]) <= limit:
                    neighbors[first].add(second)
                    neighbors[second].add(first)
    result: list[dict[str, Any]] = []
    for index, element in enumerate(elements):
        if element != "O":
            continue
        hydrogens = [other for other in neighbors[index] if elements[other] == "H"]
        heavy = [other for other in neighbors[index] if elements[other] != "H"]
        if len(hydrogens) != 1 or len(heavy) != 1:
            continue
        result.append({
            "oxygen_index": index,
            "heavy_neighbor_index": heavy[0],
            "hydrogen_index": hydrogens[0],
            "angle_deg": bond_angle_degrees(points[heavy[0]], points[index], points[hydrogens[0]]),
        })
    return result


def coordination_sites(geometry: str, *, center: Any = (0.0, 0.0, 0.0),
                       distance: float = 2.0, axis: Any = (0.0, 0.0, 1.0),
                       rotation_degrees: float = 0.0) -> list[tuple[float, float, float]]:
    """Return ideal donor positions for a supported VSEPR polyhedron."""
    key = str(geometry or "").strip().casefold().replace("-", "_")
    if key not in COORDINATION_GEOMETRIES:
        raise ChemicalCommonsenseError(
            f"unsupported coordination geometry {geometry!r}; "
            f"expected one of {sorted(COORDINATION_GEOMETRIES)}"
        )
    span = float(distance)
    if not math.isfinite(span) or span <= 0:
        raise ChemicalCommonsenseError("donor distance must be positive and finite")
    unit_vectors: dict[str, list[tuple[float, float, float]]] = {
        "linear": [(1, 0, 0), (-1, 0, 0)],
        "trigonal_planar": [
            (math.cos(math.radians(angle)), math.sin(math.radians(angle)), 0)
            for angle in (0, 120, 240)
        ],
        "tetrahedral": [(1, 1, 1), (1, -1, -1), (-1, 1, -1), (-1, -1, 1)],
        "square_planar": [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0)],
        "square_pyramidal": [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1)],
        "octahedral": [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)],
    }
    vectors = [_unit(vector) for vector in unit_vectors[key]]
    if key == "square_pyramidal":
        # Keep the square planar basal distances comparable to the apex.
        vectors[4] = (0.0, 0.0, 1.0)
    if rotation_degrees:
        angle = math.radians(rotation_degrees)
        turn = [[math.cos(angle), -math.sin(angle), 0.0],
                [math.sin(angle), math.cos(angle), 0.0], [0.0, 0.0, 1.0]]
        vectors = [_apply_rotation(turn, vector) for vector in vectors]
    requested_axis = _unit(_vector(axis, label="geometry axis"))
    if _norm(_subtract(requested_axis, (0.0, 0.0, 1.0))) > 1e-9:
        rotation = _rotation_from_to((0.0, 0.0, 1.0), requested_axis)
        vectors = [_apply_rotation(rotation, vector) for vector in vectors]
    origin = _vector(center, label="geometry center")
    return [
        (origin[0] + vector[0] * span,
         origin[1] + vector[1] * span,
         origin[2] + vector[2] * span)
        for vector in vectors
    ]


def _single_atom_ligand(element: Any, *, ligand_id: str = "terminal") -> dict[str, Any]:
    return {
        "schema_version": "1.0.0", "smiles": str(element or "").strip().capitalize(),
        "symbols": [str(element or "").strip().capitalize()],
        "coords": [(0.0, 0.0, 0.0)], "bonds": [],
        "donor_indices": [0], "donor_source": "explicit_element",
        "hydroxyl_angles_deg": [], "embedding_method": "single-atom",
    }


def _normalize_ligand(ligand: Any, *, label: str) -> dict[str, Any]:
    if isinstance(ligand, str):
        return _single_atom_ligand(ligand, ligand_id=label)
    if not isinstance(ligand, Mapping):
        raise ChemicalCommonsenseError(f"{label} must be an embedded ligand mapping or an element symbol")
    symbols = [str(item).strip().capitalize() for item in ligand.get("symbols", [])]
    coords = [_vector(item, label=f"{label} coordinate") for item in ligand.get("coords", [])]
    if not symbols or len(symbols) != len(coords):
        raise ChemicalCommonsenseError(f"{label} has inconsistent symbols/coordinates")
    donors = sorted({int(index) for index in ligand.get("donor_indices", [])})
    if not donors or any(index < 0 or index >= len(coords) for index in donors):
        raise ChemicalCommonsenseError(f"{label} has invalid donor indices")
    bonds = [tuple(int(index) for index in pair[:2]) for pair in ligand.get("bonds", [])]
    return {
        "schema_version": "1.0.0", "smiles": str(ligand.get("smiles") or ""),
        "symbols": symbols, "coords": coords, "bonds": bonds,
        "donor_indices": donors, "donor_source": str(ligand.get("donor_source") or "caller"),
        "hydroxyl_angles_deg": list(ligand.get("hydroxyl_angles_deg") or []),
        "embedding_method": str(ligand.get("embedding_method") or "caller-supplied"),
    }


def _append_fragment(assembly: dict[str, Any], ligand: Mapping[str, Any],
                     fragment_id: str, transform: Callable[[Sequence[float]], tuple[float, float, float]],
                     *, perturbation: float, seed: Any) -> list[int]:
    coords = [transform(point) for point in ligand["coords"]]
    coords = _perturb(coords, perturbation, seed)
    indices: list[int] = []
    for symbol, point in zip(ligand["symbols"], coords):
        indices.append(len(assembly["symbols"]))
        assembly["symbols"].append(symbol)
        assembly["coords"].append(point)
        assembly["fragment_ids"].append(fragment_id)
        assembly["atom_roles"].append("ligand")
    for first, second in ligand["bonds"]:
        if 0 <= first < len(coords) and 0 <= second < len(coords):
            assembly["bonds"].append(
                (indices[first], indices[second])
            )
    return indices


def _coordination_numbers(assembly: Mapping[str, Any], *, factor: float = 1.15) -> dict[str, int]:
    """Count donor contacts per metal from explicit bonds, or distance fallback."""
    symbols = assembly["symbols"]
    coords = assembly["coords"]
    bonds = list(assembly.get("bonds") or [])
    result: dict[str, int] = {}
    for metal_index, symbol in enumerate(symbols):
        if not is_metal(symbol):
            continue
        bonded: set[int] = set()
        for pair in bonds:
            if len(pair) < 2:
                continue
            first, second = int(pair[0]), int(pair[1])
            if first == metal_index:
                bonded.add(second)
            elif second == metal_index:
                bonded.add(first)
        bonded = {
            index for index in bonded
            if 0 <= index < len(symbols)
            and index != metal_index
            and symbols[index] != "H"
            and not is_metal(symbols[index])
        }
        if bonded:
            result[str(metal_index)] = len(bonded)
            continue
        count = 0
        for index, other in enumerate(symbols):
            if index == metal_index or other == "H" or other not in DONOR_ELEMENTS:
                continue
            threshold = (covalent_radius(symbol) + covalent_radius(other)) * factor
            if distance(coords[metal_index], coords[index]) <= threshold:
                count += 1
        result[str(metal_index)] = count
    return result


def build_paddlewheel(metal_1: str, metal_2: str, bridge_ligand: Any, *,
                      m_m_distance: float = 2.60, m_l_distance: float = 2.00,
                      axial_ligand_1: Any = None, axial_ligand_2: Any = None,
                      symmetry_breaking: float = 0.0,
                      random_seed: int = 20261208) -> dict[str, Any]:
    """Build a syn-syn mu2-eta1:eta1 four-bridge M2 paddlewheel generically.

    ``metal_1`` and ``metal_2`` may be the same element (homonuclear) or
    different elements (heteronuclear). Optional axial terminal ligands raise
    each metal's coordination number from four to five.
    """
    first = str(metal_1 or "").strip().capitalize()
    second = str(metal_2 or "").strip().capitalize()
    if not first or not second or not is_metal(first) or not is_metal(second):
        raise ChemicalCommonsenseError("paddlewheel centers must be metal elements")
    separation = float(m_m_distance)
    ligand_distance = float(m_l_distance)
    if not math.isfinite(separation) or separation <= 0 or not math.isfinite(ligand_distance) or ligand_distance <= 0:
        raise ChemicalCommonsenseError("paddlewheel distances must be positive and finite")
    bridge = _normalize_ligand(bridge_ligand, label="bridge ligand")
    if len(bridge["donor_indices"]) < 2:
        raise ChemicalCommonsenseError("a paddlewheel bridge needs at least two donor atoms")
    assembly: dict[str, Any] = {
        "schema_version": "1.0.0", "template": "paddlewheel",
        "symbols": [], "coords": [], "bonds": [],
        "fragment_ids": [], "atom_roles": [],
        "metal_indices": [], "bridges": [], "axial_ligands": [],
        "symmetry_breaking_angstrom": float(symmetry_breaking),
        "random_seed": int(random_seed),
    }
    first_index = 0
    second_index = 1
    assembly["symbols"].extend([first, second])
    assembly["coords"].extend([
        (0.0, 0.0, -separation / 2.0), (0.0, 0.0, separation / 2.0)
    ])
    assembly["fragment_ids"].extend([f"{first}-center", f"{second}-center"])
    assembly["atom_roles"].extend(["metal", "metal"])
    assembly["metal_indices"].extend([first_index, second_index])
    assembly["bonds"].append((first_index, second_index))

    radial = math.sqrt(max(0.25, ligand_distance ** 2 - (separation * 0.12) ** 2))
    vertical = separation * 0.12
    donor_pairs = bridge["donor_indices"][:2]
    for number, degrees in enumerate((0.0, 90.0, 180.0, 270.0)):
        angle = math.radians(degrees)
        ux, uy = math.cos(angle), math.sin(angle)
        target_first = (ux * radial, uy * radial, -separation / 2.0 + vertical)
        target_second = (ux * radial, uy * radial, separation / 2.0 - vertical)
        transform = _rigid_transform(
            [bridge["coords"][index] for index in donor_pairs],
            [target_first, target_second]
        )
        indices = _append_fragment(
            assembly, bridge, f"bridge-{number + 1}", transform,
            perturbation=float(symmetry_breaking),
            seed=int(random_seed) + number + 1,
        )
        assembly["bridges"].append({
            "bridge_id": f"bridge-{number + 1}",
            "mode": "mu2-eta1:eta1",
            "donor_atom_indices": [indices[donor_pairs[0]], indices[donor_pairs[1]]],
            "bound_metal_indices": [first_index, second_index],
            "bridging": True,
        })
        assembly["bonds"].append((first_index, indices[donor_pairs[0]]))
        assembly["bonds"].append((second_index, indices[donor_pairs[1]]))

    for metal_index, ligand, label, sign in (
        (first_index, axial_ligand_1, "axial-1", -1.0),
        (second_index, axial_ligand_2, "axial-2", 1.0),
    ):
        if ligand is None:
            continue
        normalized = _normalize_ligand(ligand, label=label)
        metal_point = assembly["coords"][metal_index]
        target = (metal_point[0], metal_point[1],
                  metal_point[2] + sign * ligand_distance)
        donor = normalized["donor_indices"][0]
        transform = _rigid_transform([normalized["coords"][donor]], [target])
        indices = _append_fragment(
            assembly, normalized, label, transform,
            perturbation=float(symmetry_breaking),
            seed=int(random_seed) + 100 + metal_index,
        )
        assembly["axial_ligands"].append({
            "ligand_id": label,
            "donor_atom_indices": [indices[donor]],
            "bound_metal_indices": [metal_index],
            "bridging": False,
        })
        assembly["bonds"].append((metal_index, indices[donor]))
    ligand_count = len(assembly["bridges"]) + len(assembly["axial_ligands"])
    assembly["bridge_count"] = len(assembly["bridges"])
    assembly["bridging_fraction"] = len(assembly["bridges"]) / ligand_count if ligand_count else 0.0
    assembly["coordination_numbers"] = _coordination_numbers(assembly)
    assembly["hydroxyl_angles_deg"] = hydroxyl_angles(
        assembly["symbols"], assembly["coords"], assembly["bonds"]
    )
    assembly["formula_hint"] = "".join(sorted(
        {first, second}
    ))
    return assembly


def build_oxo_bridged(metal_1: str, metal_2: str, *, m_o_distance: float = 1.90,
                      m_o_m_angle_degrees: float = 120.0,
                      terminal_ligand_1: Any = None, terminal_ligand_2: Any = None,
                      symmetry_breaking: float = 0.0,
                      random_seed: int = 20261208) -> dict[str, Any]:
    """Build a generic mu2-oxo-bridged M-O-M template."""
    first = str(metal_1 or "").strip().capitalize()
    second = str(metal_2 or "").strip().capitalize()
    if not first or not second or not is_metal(first) or not is_metal(second):
        raise ChemicalCommonsenseError("oxo-bridged centers must be metal elements")
    span = float(m_o_distance)
    angle = math.radians(float(m_o_m_angle_degrees))
    if not math.isfinite(span) or span <= 0 or not math.isfinite(angle):
        raise ChemicalCommonsenseError("invalid oxo-bridge geometry")
    half = angle / 2.0
    if math.cos(half) <= 0:
        raise ChemicalCommonsenseError("M-O-M angle must be below 180 degrees")
    assembly: dict[str, Any] = {
        "schema_version": "1.0.0", "template": "oxo_bridged",
        "symbols": ["O", first, second],
        "coords": [
            (0.0, 0.0, 0.0),
            (span * math.cos(half), span * math.sin(half), 0.0),
            (span * math.cos(half), -span * math.sin(half), 0.0),
        ],
        "bonds": [(0, 1), (0, 2)],
        "fragment_ids": ["oxo-bridge", f"{first}-center", f"{second}-center"],
        "atom_roles": ["donor", "metal", "metal"],
        "metal_indices": [1, 2], "bridges": [], "axial_ligands": [],
        "symmetry_breaking_angstrom": float(symmetry_breaking),
        "random_seed": int(random_seed),
    }
    assembly["bridges"].append({
        "bridge_id": "oxo-bridge", "mode": "mu2-oxo",
        "donor_atom_indices": [0], "bound_metal_indices": [1, 2],
        "bridging": True,
    })
    metal_point = assembly["coords"][1]
    outward = _unit(metal_point)
    for metal_index, ligand, label in (
        (1, terminal_ligand_1, "terminal-1"), (2, terminal_ligand_2, "terminal-2")
    ):
        if ligand is None:
            continue
        normalized = _normalize_ligand(ligand, label=label)
        direction = outward if metal_index == 1 else (outward[0], -outward[1], outward[2])
        anchor = assembly["coords"][metal_index]
        target = tuple(anchor[axis] + direction[axis] * float(m_o_distance)
                       for axis in range(3))
        donor = normalized["donor_indices"][0]
        transform = _rigid_transform([normalized["coords"][donor]], [target])
        indices = _append_fragment(
            assembly, normalized, label, transform,
            perturbation=float(symmetry_breaking),
            seed=int(random_seed) + metal_index,
        )
        assembly["axial_ligands"].append({
            "ligand_id": label, "donor_atom_indices": [indices[donor]],
            "bound_metal_indices": [metal_index], "bridging": False,
        })
        assembly["bonds"].append((metal_index, indices[donor]))
    ligand_count = len(assembly["bridges"]) + len(assembly["axial_ligands"])
    assembly["bridge_count"] = 1
    assembly["bridging_fraction"] = 1.0 / ligand_count if ligand_count else 0.0
    assembly["coordination_numbers"] = _coordination_numbers(assembly)
    assembly["m_o_m_angle_deg"] = bond_angle_degrees(
        assembly["coords"][1], assembly["coords"][0], assembly["coords"][2]
    )
    return assembly


def safe_dock_fragments(fragments: Sequence[Mapping[str, Any]], *,
                        safety_factor: float = 1.25,
                        symmetry_breaking: float = 0.0,
                        random_seed: int = 20261208) -> dict[str, Any]:
    """Dock caller-supplied fragments outward from an interface point.

    Each fragment supplies ``symbols``, ``coords``, ``attachment_point``,
    ``outward_normal`` and optionally ``contact_element``. Placement distance
    is derived from generic covalent radii times ``safety_factor`` and is
    enlarged until the fragment clears every previously placed atom, which
    prevents over-crowded metal-metal interfaces.
    """
    factor = float(safety_factor)
    if not math.isfinite(factor) or factor <= 0:
        raise ChemicalCommonsenseError("safety_factor must be positive and finite")
    assembly: dict[str, Any] = {
        "schema_version": "1.0.0", "template": "multi_fragment_dock",
        "symbols": [], "coords": [], "bonds": [],
        "fragment_ids": [], "atom_roles": [], "placements": [],
        "safety_factor": factor,
        "symmetry_breaking_angstrom": float(symmetry_breaking),
    }
    for number, raw in enumerate(fragments):
        if not isinstance(raw, Mapping):
            raise ChemicalCommonsenseError("each fragment must be a mapping")
        fragment = _normalize_ligand(raw, label=f"fragment-{number + 1}")
        point = _vector(raw.get("attachment_point"), label="attachment_point")
        normal = _unit(_vector(raw.get("outward_normal"), label="outward_normal"))
        contact = str(raw.get("contact_element") or fragment["symbols"][fragment["donor_indices"][0]])
        contact_radius = covalent_radius(contact)
        required = 0.0
        for other_symbol, other_point in zip(assembly["symbols"], assembly["coords"]):
            if other_symbol == "H":
                continue
            required = max(required, (contact_radius + covalent_radius(other_symbol)) * factor)
        offset = required if required > 0 else contact_radius * factor * 2.0
        anchor = (
            point[0] + normal[0] * offset,
            point[1] + normal[1] * offset,
            point[2] + normal[2] * offset,
        )
        donor = fragment["donor_indices"][0]
        shift = _subtract(anchor, fragment["coords"][donor])
        target_fragment = dict(fragment)
        target_fragment["coords"] = [
            (item[0] + shift[0], item[1] + shift[1], item[2] + shift[2])
            for item in fragment["coords"]
        ]
        fragment_id = str(raw.get("fragment_id") or f"fragment-{number + 1}")
        indices = _append_fragment(
            assembly, target_fragment, fragment_id,
            lambda item: (item[0], item[1], item[2]),
            perturbation=float(symmetry_breaking),
            seed=int(random_seed) + number + 1,
        )
        assembly["placements"].append({
            "fragment_id": fragment_id, "anchor": anchor,
            "outward_normal": normal, "distance": offset,
            "donor_atom_index": indices[donor],
        })
    interfragment: list[float] = []
    for first in range(len(assembly["symbols"])):
        for second in range(first + 1, len(assembly["symbols"])):
            if assembly["fragment_ids"][first] == assembly["fragment_ids"][second]:
                continue
            interfragment.append(distance(assembly["coords"][first], assembly["coords"][second]))
    assembly["min_interfragment_distance"] = min(interfragment) if interfragment else None
    assembly["coordination_numbers"] = _coordination_numbers(assembly)
    return assembly


def register_relax_backend(name: str, backend: Callable[..., dict[str, Any]]) -> None:
    """Register an optional external relaxation backend (e.g. xtb or mace)."""
    key = str(name or "").strip().casefold()
    if not key:
        raise ChemicalCommonsenseError("relax backend name must be non-empty")
    if not callable(backend):
        raise ChemicalCommonsenseError("relax backend must be callable")
    _RELAX_BACKENDS[key] = backend


def available_relax_backends() -> list[str]:
    return sorted(_RELAX_BACKENDS)


def _geometric_relax(symbols: Sequence[str], coords: Sequence[Any], *,
                     steps: int, repulsion_factor: float,
                     angle_triples: Sequence[Any] | None = None) -> list[tuple[float, float, float]]:
    points = [_vector(point, label="coordinate") for point in coords]
    radii = [covalent_radius(symbol) for symbol in symbols]
    for _ in range(max(0, int(steps))):
        shifts = [[0.0, 0.0, 0.0] for _ in points]
        for first in range(len(points)):
            for second in range(first + 1, len(points)):
                delta = _subtract(points[second], points[first])
                current = _norm(delta)
                minimum = (radii[first] + radii[second]) * float(repulsion_factor)
                if current >= minimum:
                    continue
                if current < 1e-9:
                    direction = (1.0, 0.0, 0.0)
                else:
                    direction = _unit(delta)
                magnitude = (minimum - current) * 0.5
                for axis in range(3):
                    shifts[first][axis] -= direction[axis] * magnitude
                    shifts[second][axis] += direction[axis] * magnitude
        if angle_triples:
            for triple in angle_triples:
                if len(triple) < 4:
                    continue
                first, second, third = (int(triple[0]), int(triple[1]), int(triple[2]))
                target = float(triple[3])
                if not (0 <= first < len(points) and 0 <= second < len(points) and 0 <= third < len(points)):
                    continue
                actual = bond_angle_degrees(points[first], points[second], points[third])
                delta_degrees = target - actual
                if abs(delta_degrees) < 1.0:
                    continue
                arm_a = _unit(_subtract(points[first], points[second]))
                arm_c = _unit(_subtract(points[third], points[second]))
                nudge = math.radians(delta_degrees) * 0.05
                for axis in range(3):
                    shifts[first][axis] += nudge * arm_a[axis]
                    shifts[third][axis] += nudge * arm_c[axis]
        points = [
            (points[index][0] + shifts[index][0],
             points[index][1] + shifts[index][1],
             points[index][2] + shifts[index][2])
            for index in range(len(points))
        ]
    return points


def _rdkit_relax(symbols: Sequence[str], coords: Sequence[Any], *,
                 bonds: Sequence[Any] | None, frozen_indices: Sequence[int],
                 steps: int, field: str) -> list[tuple[float, float, float]]:
    from rdkit import Chem
    from rdkit.Chem import AllChem
    mutable = Chem.RWMol()
    for symbol in symbols:
        mutable.AddAtom(Chem.Atom(str(symbol).strip().capitalize()))
    if bonds is not None:
        for pair in bonds:
            first, second = int(pair[0]), int(pair[1])
            if 0 <= first < len(symbols) and 0 <= second < len(symbols) and first != second:
                if mutable.GetBondBetweenAtoms(first, second) is None:
                    mutable.AddBond(first, second, Chem.BondType.SINGLE)
    try:
        mol = mutable.GetMol()
        Chem.SanitizeMol(mol)
    except (ValueError, RuntimeError):
        mol = mutable.GetMol()
    conformer = Chem.Conformer(len(symbols))
    for index, point in enumerate(coords):
        vector = _vector(point, label="coordinate")
        conformer.SetAtomPosition(index, vector)
    mol.RemoveAllConformers()
    conformer_id = mol.AddConformer(conformer)
    original = [_vector(point, label="coordinate") for point in coords]
    try:
        if field == "mmff":
            AllChem.MMFFOptimizeMolecule(mol, maxIters=int(steps), confId=conformer_id)
        else:
            AllChem.UFFOptimizeMolecule(mol, maxIters=int(steps), confId=conformer_id)
        final = mol.GetConformer(conformer_id)
        relaxed = [
            (float(final.GetAtomPosition(index).x),
             float(final.GetAtomPosition(index).y),
             float(final.GetAtomPosition(index).z))
            for index in range(len(symbols))
        ]
    except (ValueError, RuntimeError, IndexError):
        relaxed = list(original)
    for index in frozen_indices:
        if 0 <= index < len(relaxed):
            relaxed[index] = original[index]
    return relaxed


def pre_relax_structure(symbols: Sequence[Any], coords: Sequence[Any], *,
                        bonds: Sequence[Any] | None = None,
                        frozen_indices: Sequence[int] | None = None,
                        metal_indices: Sequence[int] | None = None,
                        backend: str = "auto", steps: int = 40,
                        forcefield: str = "uff", repulsion_factor: float = 1.05,
                        angle_triples: Sequence[Any] | None = None) -> dict[str, Any]:
    """Cheap pre-relaxation with a locked metal skeleton and graceful fallback.

    ``auto`` and the built-in ``rdkit`` backend use RDKit UFF/MMFF when
    available. Any failure (including a missing optional package) degrades to a
    pure-geometric repulsion/angle regularizer that needs no external
    dependency, so lightweight CI environments always succeed. External
    backends can be injected with :func:`register_relax_backend`.
    """
    elements = [str(symbol or "").strip().capitalize() for symbol in symbols]
    points = [_vector(point, label="coordinate") for point in coords]
    if not elements or len(elements) != len(points):
        raise ChemicalCommonsenseError("symbols and coords must be non-empty and equal length")
    frozen: set[int] = {int(index) for index in (frozen_indices or ())}
    frozen.update(int(index) for index in (metal_indices or ()))
    frozen = {index for index in frozen if 0 <= index < len(points)}
    key = str(backend or "auto").strip().casefold()
    notes: list[str] = []
    backend_used = key
    try:
        if key == "geometric":
            relaxed = _geometric_relax(
                elements, points, steps=steps, repulsion_factor=repulsion_factor,
                angle_triples=angle_triples,
            )
            backend_used = "geometric"
            notes.append("explicit geometric backend requested")
        elif key in {"auto", "rdkit", "uff", "mmff"}:
            field = "mmff" if key == "mmff" else str(forcefield or "uff").strip().casefold()
            relaxed = _rdkit_relax(
                elements, points, bonds=bonds, frozen_indices=frozen,
                steps=steps, field=field,
            )
            backend_used = f"rdkit-{field}"
        elif key in _RELAX_BACKENDS:
            result = _RELAX_BACKENDS[key](
                symbols=elements, coords=points, bonds=bonds,
                frozen_indices=sorted(frozen), steps=steps,
            )
            if not isinstance(result, Mapping):
                raise ChemicalCommonsenseError("external relax backend must return a mapping")
            candidate = [_vector(item, label="relaxed coordinate") for item in result.get("coords", [])]
            if len(candidate) != len(points):
                raise ChemicalCommonsenseError("external relax backend returned the wrong atom count")
            relaxed = candidate
            backend_used = key
            notes.extend(str(item) for item in result.get("notes", []))
        else:
            raise ChemicalCommonsenseError(f"unknown relax backend {backend!r}")
    except Exception as exc:  # graceful degradation is intentional
        if key not in {"auto", "rdkit", "uff", "mmff"} and key not in _RELAX_BACKENDS:
            raise
        notes.append(f"{type(exc).__name__}: {exc}; used geometric fallback")
        backend_used = "geometric"
        relaxed = _geometric_relax(
            elements, points, steps=steps, repulsion_factor=repulsion_factor,
            angle_triples=angle_triples,
        )
    for index in frozen:
        relaxed[index] = points[index]
    return {
        "schema_version": "1.0.0", "symbols": elements,
        "coords": relaxed, "backend_used": backend_used,
        "frozen_indices": sorted(frozen), "notes": notes,
        "steps": int(steps), "scientific_approval": "NOT_CLAIMED",
    }


__all__ = [
    "ChemicalCommonsenseError", "COVALENT_RADII", "METAL_ELEMENTS", "DONOR_ELEMENTS",
    "COORDINATION_GEOMETRIES", "covalent_radius", "is_metal", "distance",
    "bond_angle_degrees", "molecular_span", "hydroxyl_angles",
    "embed_ligand_3d", "coordination_sites", "build_paddlewheel",
    "build_oxo_bridged", "safe_dock_fragments", "register_relax_backend",
    "available_relax_backends", "pre_relax_structure",
]
