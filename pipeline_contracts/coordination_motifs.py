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

def _mean_point(points: Sequence[Sequence[float]]) -> tuple[float, float, float]:
    if not points:
        raise ChemicalCommonsenseError("at least one coordinate is required")
    return tuple(sum(float(point[axis]) for point in points) / len(points) for axis in range(3))  # type: ignore[return-value]


def _rotate_about_axis(point: Sequence[float], origin: Sequence[float], axis: Sequence[float],
                       angle_degrees: float) -> tuple[float, float, float]:
    """Rotate one point around an arbitrary axis using Rodrigues' formula."""
    unit_axis = _unit(axis)
    relative = _subtract(point, origin)
    angle = math.radians(float(angle_degrees))
    cosine, sine = math.cos(angle), math.sin(angle)
    cross = _cross(unit_axis, relative)
    projection = _dot(unit_axis, relative) * (1.0 - cosine)
    return tuple(float(origin[i]) + relative[i] * cosine + cross[i] * sine + unit_axis[i] * projection
                 for i in range(3))  # type: ignore[return-value]


def _normalise_atom_records(atoms: Any, coords: Sequence[Any] | None, *,
                            label: str) -> tuple[list[str], list[tuple[float, float, float]], list[tuple[int, int]], list[int]]:
    """Accept symbols+coordinates or atom records without changing geometry."""
    records: Sequence[Any] | None = None
    bonds: Sequence[Any] = ()
    donors: Sequence[Any] = ()
    symbols: Sequence[Any] | None = None
    points: Sequence[Any] | None = coords
    if isinstance(atoms, Mapping):
        bonds = atoms.get("bonds")
        if bonds is None:
            bonds = ()
        donors = atoms.get("donor_indices")
        if donors is None:
            donors = atoms.get("anchor_indices")
        if donors is None:
            donors = ()
        if atoms.get("atoms") is not None:
            records = atoms.get("atoms")
        else:
            symbols = atoms.get("symbols")
            if symbols is None:
                symbols = atoms.get("elements")
            if points is None:
                points = atoms.get("coords")
                if points is None:
                    points = atoms.get("coordinates")
    elif isinstance(atoms, Sequence) and not isinstance(atoms, (str, bytes)):
        if atoms and isinstance(atoms[0], Mapping):
            records = atoms
        elif atoms and isinstance(atoms[0], Sequence) and not isinstance(atoms[0], (str, bytes)):
            first = atoms[0]
            if len(first) == 2 and isinstance(first[0], str):
                records = atoms
            else:
                symbols = atoms
        else:
            symbols = atoms
    else:
        raise ChemicalCommonsenseError(f"{label} must be atom records or element symbols")

    if records is not None:
        record_symbols: list[str] = []
        record_coords: list[Any] = []
        for record in records:
            if isinstance(record, Mapping):
                symbol = record.get("symbol")
                if symbol is None:
                    symbol = record.get("element")
                point = record.get("coords")
                if point is None:
                    point = record.get("coordinate")
                if point is None:
                    point = record.get("position")
                if point is None and all(key in record for key in ("x", "y", "z")):
                    point = (record["x"], record["y"], record["z"])
            else:
                try:
                    symbol, point = record[0], record[1]
                except (TypeError, IndexError) as exc:
                    raise ChemicalCommonsenseError(
                        f"{label} atom records need a symbol and 3D coordinate"
                    ) from exc
            record_symbols.append(str(symbol or "").strip().capitalize())
            record_coords.append(point)
        symbols = record_symbols
        if points is None:
            points = record_coords

    if symbols is None or points is None:
        raise ChemicalCommonsenseError(f"{label} requires both element symbols and 3D coordinates")
    elements = [str(symbol or "").strip().capitalize() for symbol in symbols]
    coordinates = [_vector(point, label=f"{label} coordinate") for point in points]
    if not elements or len(elements) != len(coordinates):
        raise ChemicalCommonsenseError(f"{label} symbols and coordinates must be non-empty and equal length")
    if any(not symbol for symbol in elements):
        raise ChemicalCommonsenseError(f"{label} contains an empty element symbol")
    normalized_bonds: list[tuple[int, int]] = []
    for pair in bonds:
        if len(pair) < 2:
            continue
        first, second = int(pair[0]), int(pair[1])
        if first < 0 or second < 0 or first >= len(elements) or second >= len(elements) or first == second:
            raise ChemicalCommonsenseError(f"{label} bond index is outside the atom array")
        normalized_bonds.append((first, second))
    normalized_donors = [int(index) for index in donors]
    return elements, coordinates, normalized_bonds, normalized_donors

def _normalise_adsorbate_atoms(atoms: Any) -> dict[str, Any]:
    symbols, coords, bonds, donors = _normalise_atom_records(atoms, None, label="adsorbate_atoms")
    if not donors:
        donors = [index for index, symbol in enumerate(symbols) if symbol in DONOR_ELEMENTS][:1]
    if not donors:
        donors = [0]
    return _normalize_ligand({
        "symbols": symbols, "coords": coords, "bonds": bonds,
        "donor_indices": donors, "embedding_method": "caller-supplied",
    }, label="adsorbate")


def _automatic_site_normal(substrate_coords: Sequence[Sequence[float]],
                           site_indices: Sequence[int]) -> tuple[float, float, float]:
    """Infer a local surface normal and orient it away from the substrate centroid."""
    center = _mean_point([substrate_coords[index] for index in site_indices])
    substrate_center = _mean_point(substrate_coords)
    outward = _subtract(center, substrate_center)
    if len(site_indices) == 1:
        if _norm(outward) < 1e-10:
            neighbors = sorted(
                (index for index in range(len(substrate_coords)) if index not in site_indices),
                key=lambda index: distance(substrate_coords[index], center),
            )[:min(8, max(1, len(substrate_coords) - 1))]
            if neighbors:
                shell_center = _mean_point([substrate_coords[index] for index in neighbors])
                outward = _subtract(center, shell_center)
        if _norm(outward) < 1e-10:
            raise ChemicalCommonsenseError("the top-site outward direction is ambiguous; pass normal_vector")
        return _unit(outward)

    if _norm(outward) < 1e-10:
        raise ChemicalCommonsenseError("the substrate centroid cannot orient this local normal; pass normal_vector")
    outward_unit = _unit(outward)
    site_vectors = [
        _subtract(substrate_coords[index], center)
        for index in site_indices
        if _norm(_subtract(substrate_coords[index], center)) > 1e-10
    ]
    best_normal: tuple[float, float, float] | None = None
    best_score = 0.0

    # A hollow site is defined by its selected atoms. Prefer their own plane
    # instead of letting a lower substrate layer distort the local normal.
    if len(site_vectors) >= 2:
        for first in range(len(site_vectors)):
            for second in range(first + 1, len(site_vectors)):
                candidate = _cross(site_vectors[first], site_vectors[second])
                area = _norm(candidate)
                if area > best_score:
                    best_score, best_normal = area, candidate

    # For a bridge edge (or collinear hollow selection), find a nearby
    # non-site atom lying in the local tangent direction, then cross it with
    # the site edge. Substrate atoms displaced along the inward normal are
    # down-weighted, preventing a bottom layer from defining a side-facing normal.
    if best_normal is None or best_score < 1e-10:
        if not site_vectors:
            raise ChemicalCommonsenseError("the local site does not define a surface normal; pass normal_vector")
        edge = max(site_vectors, key=_norm)
        neighbors = sorted(
            (index for index in range(len(substrate_coords)) if index not in site_indices),
            key=lambda index: distance(substrate_coords[index], center),
        )[:min(24, max(1, len(substrate_coords) - len(site_indices)))]
        for index in neighbors:
            local_vector = _subtract(substrate_coords[index], center)
            if _norm(local_vector) < 1e-10:
                continue
            candidate = _cross(edge, local_vector)
            area = _norm(candidate)
            tangent_weight = max(0.0, 1.0 - abs(_dot(_unit(local_vector), outward_unit)))
            score = area * tangent_weight
            if score > best_score:
                best_score, best_normal = score, candidate

    if best_normal is None or best_score < 1e-10:
        raise ChemicalCommonsenseError(
            "the local site does not define a unique surface normal; pass normal_vector"
        )
    normal = _unit(best_normal)
    orientation = _dot(normal, outward_unit)
    if abs(orientation) < 1e-10:
        raise ChemicalCommonsenseError(
            "the local normal is tangent to the centroid direction; pass normal_vector"
        )
    return normal if orientation > 0 else (-normal[0], -normal[1], -normal[2])

def _anchor_outward_direction(ligand: Mapping[str, Any], anchor_index: int) -> tuple[float, float, float] | None:
    coordinates = ligand["coords"]
    neighbors = sorted({
        second if first == anchor_index else first
        for first, second in ligand["bonds"]
        if first == anchor_index or second == anchor_index
    })
    if not neighbors:
        neighbors = [index for index in range(len(coordinates)) if index != anchor_index]
    if not neighbors:
        return None
    center = _mean_point([coordinates[index] for index in neighbors])
    direction = _subtract(coordinates[anchor_index], center)
    return _unit(direction) if _norm(direction) >= 1e-10 else None


def _farthest_site_pair(substrate_coords: Sequence[Sequence[float]],
                        site_indices: Sequence[int]) -> tuple[int, int] | None:
    if len(site_indices) < 2:
        return None
    best_pair = (site_indices[0], site_indices[1])
    best_distance = -1.0
    for position, first in enumerate(site_indices):
        for second in site_indices[position + 1:]:
            separation = distance(substrate_coords[first], substrate_coords[second])
            if separation > best_distance:
                best_distance, best_pair = separation, (first, second)
    return best_pair



def _placement_anchor_transform(source: Sequence[Sequence[float]],
                                target: Sequence[Sequence[float]]) -> Callable[[Sequence[float]], tuple[float, float, float]]:
    """Fit one/two anchors without rejecting coincident special geometries."""
    if len(source) == 2 and (
        distance(source[0], source[1]) < 1e-12
        or distance(target[0], target[1]) < 1e-12
    ):
        source_center = _mean_point(source)
        target_center = _mean_point(target)
        shift = _subtract(target_center, source_center)
        return lambda point: tuple(float(point[axis]) + shift[axis] for axis in range(3))  # type: ignore[return-value]
    return _rigid_transform(source, target)

def _minimum_nonbonded_clearance(adsorbate_coords: Sequence[Sequence[float]],
                                substrate_coords: Sequence[Sequence[float]],
                                anchor_indices: Sequence[int],
                                site_indices: Sequence[int]) -> float | None:
    nonanchors = [point for index, point in enumerate(adsorbate_coords) if index not in anchor_indices]
    nonsites = [point for index, point in enumerate(substrate_coords) if index not in site_indices]
    if not nonanchors or not nonsites:
        return None
    return min(distance(first, second) for first in nonanchors for second in nonsites)


def place_adsorbate_on_site(
    substrate_atoms: Any,
    substrate_coords: Sequence[Any] | None = None,
    *,
    site_indices: Sequence[int],
    adsorbate_smiles: str | None = None,
    adsorbate_atoms: Any = None,
    anchor_indices: Sequence[int] | None = None,
    normal_vector: Any = None,
    bond_length_angstrom: float | None = None,
    bond_length_scale: float = 1.05,
    clearance_target_angstrom: float = 2.0,
    azimuth_step_degrees: float = 15.0,
    tilt_angles_degrees: Sequence[float] = (0.0,),
    max_normal_lift_angstrom: float = 8.0,
    lift_step_angstrom: float = 0.1,
    pre_relax: bool = False,
    forcefield: str = "mmff",
    random_seed: int = 20261210,
    include_advisory_card: bool = False,
    substrate_bonds: Sequence[Any] | None = None,
) -> dict[str, Any]:
    """Constructively place a caller-supplied adsorbate on a generic surface site.

    substrate_atoms accepts element symbols plus substrate_coords, a mapping
    with symbols/coords, or atom records with symbol/coords. adsorbate_smiles
    takes precedence when supplied and uses RDKit ETKDGv3 plus MMFF/UFF;
    otherwise adsorbate_atoms accepts atom records or symbols/coordinates.
    Site indices are zero-based. One, two, and three-or-more sites are top,
    bridge, and hollow respectively. One or two adsorbate anchors are supported.
    The substrate is copied verbatim; construction acts only on the adsorbate.
    """
    substrate_symbols, fixed_substrate_coords, parsed_substrate_bonds, _ = _normalise_atom_records(
        substrate_atoms, substrate_coords, label="substrate_atoms"
    )
    if substrate_bonds is not None:
        parsed_substrate_bonds = [(int(pair[0]), int(pair[1])) for pair in substrate_bonds if len(pair) >= 2]
    provided_sites = [int(index) for index in site_indices]
    selected_sites = list(dict.fromkeys(provided_sites))
    if not selected_sites or any(index < 0 or index >= len(substrate_symbols) for index in selected_sites):
        raise ChemicalCommonsenseError("site_indices must contain valid zero-based substrate atom indices")
    if len(selected_sites) != len(provided_sites):
        raise ChemicalCommonsenseError("site_indices must not contain duplicates")

    if adsorbate_smiles is not None:
        ligand = embed_ligand_3d(
            adsorbate_smiles, donor_indices=anchor_indices, forcefield=forcefield,
            random_seed=random_seed,
        )
        input_source = "adsorbate_smiles"
    elif adsorbate_atoms is not None:
        ligand = _normalise_adsorbate_atoms(adsorbate_atoms)
        input_source = "adsorbate_atoms"
    else:
        raise ChemicalCommonsenseError("provide adsorbate_smiles or adsorbate_atoms")

    selected_anchors = ([int(index) for index in anchor_indices] if anchor_indices is not None
                        else [int(ligand["donor_indices"][0])])
    if len(selected_anchors) not in {1, 2}:
        raise ChemicalCommonsenseError("anchor_indices must identify one or two adsorbate atoms")
    if len(set(selected_anchors)) != len(selected_anchors) or any(
        index < 0 or index >= len(ligand["symbols"]) for index in selected_anchors
    ):
        raise ChemicalCommonsenseError("anchor_indices contain an invalid or duplicate adsorbate atom index")

    explicit_length = None if bond_length_angstrom is None else float(bond_length_angstrom)
    if explicit_length is not None and (not math.isfinite(explicit_length) or explicit_length <= 0):
        raise ChemicalCommonsenseError("bond_length_angstrom must be positive and finite")
    scale = float(bond_length_scale)
    clearance_target = float(clearance_target_angstrom)
    azimuth_step = float(azimuth_step_degrees)
    lift_step = float(lift_step_angstrom)
    max_lift = float(max_normal_lift_angstrom)
    if not math.isfinite(scale) or scale <= 0:
        raise ChemicalCommonsenseError("bond_length_scale must be positive and finite")
    if not math.isfinite(clearance_target) or clearance_target < 0:
        raise ChemicalCommonsenseError("clearance_target_angstrom must be finite and non-negative")
    if not math.isfinite(azimuth_step) or azimuth_step <= 0:
        raise ChemicalCommonsenseError("azimuth_step_degrees must be positive and finite")
    if not math.isfinite(lift_step) or lift_step <= 0 or not math.isfinite(max_lift) or max_lift < 0:
        raise ChemicalCommonsenseError("normal lift settings must be finite, with a positive step and non-negative maximum")

    if normal_vector is None:
        surface_normal = _automatic_site_normal(fixed_substrate_coords, selected_sites)
        normal_source = "automatic"
    else:
        surface_normal = _unit(_vector(normal_vector, label="normal_vector"))
        normal_source = "caller"

    site_type = "top" if len(selected_sites) == 1 else ("bridge" if len(selected_sites) == 2 else "hollow")
    site_center = _mean_point([fixed_substrate_coords[index] for index in selected_sites])
    target_site_pair = _farthest_site_pair(fixed_substrate_coords, selected_sites) if len(selected_anchors) == 2 else None

    target_lengths: list[float] = []
    for anchor_position, anchor_index in enumerate(selected_anchors):
        if explicit_length is not None:
            target_length = explicit_length
        else:
            site_index = target_site_pair[anchor_position] if target_site_pair is not None else selected_sites[0]
            target_length = (
                covalent_radius(substrate_symbols[site_index])
                + covalent_radius(ligand["symbols"][anchor_index]) * scale
            )
        target_lengths.append(target_length)

    if len(selected_anchors) == 1:
        target_anchor_points = [tuple(site_center[axis] + surface_normal[axis] * target_lengths[0]
                                      for axis in range(3))]
        anchor_site_indices: list[int | None] = [selected_sites[0] if len(selected_sites) == 1 else None]
    elif target_site_pair is not None:
        target_anchor_points = [
            tuple(fixed_substrate_coords[site_index][axis] + surface_normal[axis] * target_lengths[position]
                  for axis in range(3))
            for position, site_index in enumerate(target_site_pair)
        ]
        anchor_site_indices = list(target_site_pair)
    else:
        pair_vector = _subtract(ligand["coords"][selected_anchors[1]], ligand["coords"][selected_anchors[0]])
        tangent = _subtract(pair_vector, tuple(_dot(pair_vector, surface_normal) * surface_normal[axis]
                                              for axis in range(3)))
        if _norm(tangent) < 1e-10:
            helper = (1.0, 0.0, 0.0) if abs(surface_normal[0]) < 0.9 else (0.0, 1.0, 0.0)
            tangent = _cross(surface_normal, helper)
        tangent = _unit(tangent)
        pair_span = distance(ligand["coords"][selected_anchors[0]], ligand["coords"][selected_anchors[1]])
        mean_length = sum(target_lengths) / len(target_lengths)
        midpoint = tuple(site_center[axis] + surface_normal[axis] * mean_length for axis in range(3))
        target_anchor_points = [
            tuple(midpoint[axis] - tangent[axis] * pair_span / 2.0 for axis in range(3)),
            tuple(midpoint[axis] + tangent[axis] * pair_span / 2.0 for axis in range(3)),
        ]
        anchor_site_indices = [None, None]

    ligand_coords = list(ligand["coords"])
    pre_relax_report: dict[str, Any] = {
        "requested": bool(pre_relax), "applied": False, "backend_used": None, "notes": [],
    }
    if pre_relax:
        if ligand["bonds"]:
            relaxed = pre_relax_structure(
                ligand["symbols"], ligand_coords, bonds=ligand["bonds"],
                frozen_indices=selected_anchors, forcefield=forcefield, steps=24,
            )
            ligand_coords = list(relaxed["coords"])
            pre_relax_report.update({
                "applied": True, "backend_used": relaxed.get("backend_used"),
                "notes": list(relaxed.get("notes") or []),
            })
        else:
            pre_relax_report["notes"].append(
                "No adsorbate bond topology was supplied; internal-coordinate relaxation was skipped."
            )

    if len(selected_anchors) == 1:
        attachment_direction = _anchor_outward_direction({**ligand, "coords": ligand_coords}, selected_anchors[0])
        if attachment_direction is not None:
            orient = _rotation_from_to(
                attachment_direction, (-surface_normal[0], -surface_normal[1], -surface_normal[2])
            )
            anchor_origin = ligand_coords[selected_anchors[0]]
            ligand_coords = [
                tuple(anchor_origin[axis] + _apply_rotation(orient, _subtract(point, anchor_origin))[axis]
                      for axis in range(3))
                for point in ligand_coords
            ]

    initial_alignment = _placement_anchor_transform(
        [ligand_coords[index] for index in selected_anchors], target_anchor_points
    )
    oriented_coords = [initial_alignment(point) for point in ligand_coords]
    target_center = _mean_point(target_anchor_points)
    helper_axis = (1.0, 0.0, 0.0) if abs(surface_normal[0]) < 0.9 else (0.0, 1.0, 0.0)
    tilt_axis = _unit(_cross(surface_normal, helper_axis))
    raw_tilts = [float(value) for value in ((0.0,) if tilt_angles_degrees is None else tilt_angles_degrees)] or [0.0]
    if any(not math.isfinite(value) for value in raw_tilts):
        raise ChemicalCommonsenseError("tilt_angles_degrees must contain finite values")
    azimuth_count = max(1, int(math.ceil(360.0 / azimuth_step)))
    azimuth_values = [index * azimuth_step for index in range(azimuth_count)]

    best_coords: list[tuple[float, float, float]] | None = None
    best_clearance: float | None = None
    best_score = -math.inf
    selected_azimuth, selected_tilt = 0.0, 0.0
    for azimuth in azimuth_values:
        spun = [_rotate_about_axis(point, target_center, surface_normal, azimuth) for point in oriented_coords]
        for tilt in raw_tilts:
            tilted = ([_rotate_about_axis(point, target_center, tilt_axis, tilt) for point in spun]
                      if tilt else list(spun))
            anchor_alignment = _placement_anchor_transform(
                [tilted[index] for index in selected_anchors], target_anchor_points
            )
            candidate = [anchor_alignment(point) for point in tilted]
            clearance = _minimum_nonbonded_clearance(
                candidate, fixed_substrate_coords, selected_anchors, selected_sites
            )
            score = clearance if clearance is not None else math.inf
            if best_coords is None or score > best_score + 1e-12:
                best_coords, best_clearance, best_score = candidate, clearance, score
                selected_azimuth, selected_tilt = float(azimuth % 360.0), float(tilt)

    if best_coords is None:
        raise ChemicalCommonsenseError("adsorbate placement scan produced no candidate")
    lifted_coords = list(best_coords)
    lift_distance = 0.0
    while best_clearance is not None and best_clearance < clearance_target and lift_distance + lift_step <= max_lift + 1e-12:
        lifted_coords = [
            tuple(point[axis] + surface_normal[axis] * lift_step for axis in range(3))
            for point in lifted_coords
        ]
        lift_distance += lift_step
        best_clearance = _minimum_nonbonded_clearance(
            lifted_coords, fixed_substrate_coords, selected_anchors, selected_sites
        )

    anchor_site_distances: list[dict[str, Any]] = []
    for position, anchor_index in enumerate(selected_anchors):
        site_index = anchor_site_indices[position]
        comparison_point = fixed_substrate_coords[site_index] if site_index is not None else site_center
        anchor_site_distances.append({
            "adsorbate_anchor_index": anchor_index,
            "substrate_site_atom_index": site_index,
            "site_indices": list(selected_sites),
            "distance_angstrom": distance(lifted_coords[anchor_index], comparison_point),
            "target_bond_length_angstrom": target_lengths[position],
        })

    substrate_count = len(substrate_symbols)
    combined_symbols = list(substrate_symbols) + list(ligand["symbols"])
    combined_coords = list(fixed_substrate_coords) + list(lifted_coords)
    combined_bonds = [list(pair) for pair in parsed_substrate_bonds]
    combined_bonds.extend([[substrate_count + first, substrate_count + second] for first, second in ligand["bonds"]])
    coordination_bonds: list[list[int]] = []
    for position, anchor_index in enumerate(selected_anchors):
        site_index = anchor_site_indices[position]
        if site_index is not None:
            coordination_bonds.append([site_index, substrate_count + anchor_index])
    if len(selected_anchors) == 1 and len(selected_sites) > 1:
        coordination_bonds.extend([[site_index, substrate_count + selected_anchors[0]] for site_index in selected_sites])
    combined_bonds.extend(coordination_bonds)

    minimum_clearance = _minimum_nonbonded_clearance(
        lifted_coords, fixed_substrate_coords, selected_anchors, selected_sites
    )
    clearance_reached = None if minimum_clearance is None else bool(minimum_clearance >= clearance_target)
    atom_records = [
        {"symbol": symbol, "coords": [float(value) for value in point],
         "role": "substrate" if index < substrate_count else "adsorbate"}
        for index, (symbol, point) in enumerate(zip(combined_symbols, combined_coords))
    ]
    result: dict[str, Any] = {
        "schema_version": "1.0.0", "status": "CONSTRUCTED", "input_source": input_source,
        "site_type": site_type, "site_indices": list(selected_sites),
        "site_center": [float(value) for value in site_center],
        "normal_vector": [float(value) for value in surface_normal], "normal_source": normal_source,
        "anchor_indices": list(selected_anchors), "anchor_site_distances": anchor_site_distances,
        "selected_azimuth_degrees": selected_azimuth, "selected_tilt_degrees": selected_tilt,
        "azimuth_scan_count": len(azimuth_values),
        "clearance_target_angstrom": clearance_target,
        "minimum_nonbonded_clearance_angstrom": minimum_clearance,
        "clearance_target_reached": clearance_reached, "normal_lift_angstrom": lift_distance,
        "pre_relax": pre_relax_report, "adsorbate_embedding_method": ligand.get("embedding_method"),
        "symbols": combined_symbols, "coords": [[float(value) for value in point] for point in combined_coords],
        "atoms": atom_records, "bonds": combined_bonds,
        "coordination_bonds": coordination_bonds,
        "substrate_atom_count": substrate_count, "adsorbate_atom_count": len(ligand["symbols"]),
        "adsorbate_atom_offset": substrate_count,
        "adsorbate_bonds": [list(pair) for pair in ligand["bonds"]],
        "adsorbate_internal_coords_before_placement": [[float(value) for value in point] for point in ligand_coords],
        "warnings": [],
    }
    if clearance_reached is False:
        result["warnings"].append(
            "The soft clearance target was not reached within max_normal_lift_angstrom; "
            "the best-effort structure is returned without a geometry hard block."
        )

    if include_advisory_card:
        from .structure_advisory import StructureAdvisoryCard
        card = StructureAdvisoryCard()
        card.geometry = {
            "symbols": list(combined_symbols),
            "coords": [[float(value) for value in point] for point in combined_coords],
            "site_type": site_type, "normal_vector": [float(value) for value in surface_normal],
        }
        if clearance_reached is False:
            card.advisories.append({
                "code": "ADSORBATE_CLEARANCE_TARGET_NOT_REACHED", "severity": "SOFT",
                "blocking": False, "minimum_clearance_angstrom": minimum_clearance,
                "target_clearance_angstrom": clearance_target,
                "message": "Placement clearance is a construction objective, not an execution gate.",
            })
        card.hard_blocks = []
        card.hard_block = False
        result["advisory_card"] = card.to_dict()
    return result


__all__ += ["place_adsorbate_on_site"]
