# Generic adsorbate placement engine

The public entry point is pipeline_contracts.place_adsorbate_on_site.
It creates a deterministic, constructive starting geometry and does not claim
scientific approval or replace subsequent electronic-structure optimization.

## Input forms

The substrate can be supplied as element symbols plus a parallel coordinate
array, as a mapping with symbols and coords, or as atom records containing
symbol and coords. Site indices are zero-based.

An adsorbate can be supplied as a SMILES string (RDKit ETKDGv3 followed by
MMFF/UFF optimization) or directly as atom records / parallel symbols and
coordinates. Direct coordinates are retained as the source internal geometry.
SMILES is preferred when both input forms are supplied. One or two
anchor_indices can be selected explicitly.

The automatic site normal uses the site-to-substrate-centroid direction for a
top site and a local surface plane for bridge/hollow sites, oriented away from
the substrate centroid. Ambiguous automatic directions require an explicit
normal_vector rather than guessing an inward direction.

## Placement and soft objectives

The default bond length is derived from generic covalent radii:
r_cov(site) + r_cov(anchor) * bond_length_scale. A deterministic azimuth scan
(default 24 orientations at 15-degree increments) maximizes the minimum
distance between non-anchor adsorbate atoms and non-site substrate atoms.
The optional clearance target is a soft construction objective: the function
may raise the adsorbate along the normal in small increments and always returns
the best-effort structure if the configured lift range is exhausted.

The substrate coordinate array is copied without transformation. Rigid
rotation/translation preserves adsorbate internal distances and angles unless
pre_relax=True, which explicitly opts into the existing
pre_relax_structure() helper with anchor atoms frozen.

The JSON-serializable receipt contains combined atom records/coordinates,
site and normal diagnostics, selected azimuth/tilt, anchor-site distances,
minimum non-bonded clearance, lift amount, relaxation metadata, and an
optional non-blocking StructureAdvisoryCard. No chemistry-specific distances,
angles, molecule names, catalyst names, jobs, or local paths are hard-coded.
