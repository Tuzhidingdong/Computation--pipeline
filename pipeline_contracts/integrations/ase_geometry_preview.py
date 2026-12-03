"""Deterministic isometric geometry preview for v4.1 model candidate review.

This is a geometry thumbnail derived from the generated structure/topology files.
It is not a scientific interpretation, validation or approval.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping


_ELEMENT_COLORS = {
    "H": "#f0f0f0", "C": "#606060", "N": "#3050f8", "O": "#ff0d0d",
    "F": "#90e050", "P": "#ff8000", "S": "#ffff30", "Cl": "#1ff01f",
    "Cu": "#c88033", "Sn": "#668080", "Fe": "#e06633", "Ni": "#50d050",
}


def render_geometry_preview(candidate: Mapping[str, Any], output_path: str | Path) -> Path:
    """Render a labeled, orthographic atom/bond preview from actual Builder outputs."""
    try:
        from ase.io import read as ase_read
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise RuntimeError("ASE and Pillow are required for the local geometry preview renderer") from exc

    structure_path = Path(candidate["structure_path"]).expanduser().resolve(strict=True)
    topology_path = Path(candidate["topology_path"]).expanduser().resolve(strict=True)
    atoms = ase_read(str(structure_path), index=0)
    atom_ids = atoms.arrays.get("atom_id")
    if atom_ids is None or len(atom_ids) != len(atoms):
        raise ValueError("geometry preview requires the Builder's explicit atom_id array")
    ids = [
        item.decode("utf-8") if isinstance(item, bytes) else str(item)
        for item in atom_ids.tolist()
    ]
    if len(set(ids)) != len(ids) or any(not item for item in ids):
        raise ValueError("geometry preview atom IDs must be unique and non-empty")
    topology = json.loads(topology_path.read_text(encoding="utf-8"))
    bonds = topology.get("bonds")
    if not isinstance(bonds, list):
        raise ValueError("topology file must contain an explicit bonds list")

    positions = atoms.get_positions().tolist()
    # Fixed isometric projection: a visual aid only, not a coordinate transform.
    projected = [
        (0.8660254 * (xyz[0] - xyz[1]), 0.5 * (xyz[0] + xyz[1]) - xyz[2])
        for xyz in positions
    ]
    width, height, margin = 960, 720, 90
    xs = [item[0] for item in projected]
    ys = [item[1] for item in projected]
    span = max(max(xs) - min(xs), max(ys) - min(ys), 1.0)
    scale = min((width - 2 * margin) / span, (height - 2 * margin - 70) / span)
    center_x = (min(xs) + max(xs)) / 2
    center_y = (min(ys) + max(ys)) / 2
    points = [
        (int(width / 2 + (x - center_x) * scale),
         int((height - 35) / 2 - (y - center_y) * scale))
        for x, y in projected
    ]
    id_to_index = {atom_id: index for index, atom_id in enumerate(ids)}
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 18)
        small = ImageFont.truetype("DejaVuSans.ttf", 14)
        title_font = ImageFont.truetype("DejaVuSans.ttf", 22)
    except OSError:
        font = small = title_font = ImageFont.load_default()

    for bond in bonds:
        first, second = str(bond.get("atom1") or ""), str(bond.get("atom2") or "")
        if first not in id_to_index or second not in id_to_index:
            raise ValueError(f"topology contains an unknown bond atom: {first}, {second}")
        draw.line(
            [points[id_to_index[first]], points[id_to_index[second]]],
            fill="#404040", width=5,
        )
    for index, (atom_id, symbol, point) in enumerate(zip(ids, atoms.get_chemical_symbols(), points)):
        radius = 20
        color = _ELEMENT_COLORS.get(symbol, "#80a0a0")
        draw.ellipse(
            (point[0] - radius, point[1] - radius, point[0] + radius, point[1] + radius),
            fill=color, outline="#222222", width=2,
        )
        draw.text((point[0] + radius + 6, point[1] - 9), f"{symbol} · {atom_id}", fill="#222222", font=small)

    draw.text((28, 22), f"Candidate geometry: {candidate.get('candidate_id', structure_path.parent.name)}",
              fill="#222222", font=title_font)
    draw.text((28, height - 34), "Isometric coordinate preview · not a scientific interpretation",
              fill="#606060", font=small)
    output = Path(output_path).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    image.save(output, format="PNG")
    return output


__all__ = ["render_geometry_preview"]
