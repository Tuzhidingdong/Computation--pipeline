# Source-backed ligand fixture

This fixture is copied byte-for-byte from the RDKit upstream test-data tree:

- Upstream repository: https://github.com/rdkit/rdkit
- Immutable upstream commit: `b7bd112ceaa1c6b3dcbf001f42751dca7c47f5e9`
- Upstream path: `Code/GraphMol/Depictor/test_data/1XP0_ligand.sdf`
- Upstream Git blob SHA-1: `0673de52d93f4a5bd5d4df9132d9c78fcf8ae29a`
- Byte length: 4703
- Upstream license: RDKit BSD 3-Clause (`license.txt` at the same immutable commit)

The SDF header records ligand `1XP0_VDN_A_201`, states that the coordinates were taken from PDB `1XP0`, chain A, residue 201, model 1, and reports 34 atoms and 37 bonds. The test uses its explicit V2000 atom/bond records as source connectivity and preserves file-order atom identity.

This is a source-backed parser/lineage fixture, **not** a claim that this ligand is chemically compatible with a metal site in the target project. A single N atom is designated as a test-only allowed donor solely to exercise the explicit donor-map pathway. The donor designation is not a scientific conclusion, and the synthetic Cu partner is only a harness component. No geometry optimization or scientific approval occurs.

The fixture is redistributed under the upstream BSD 3-Clause terms. The complete upstream copyright notice, conditions and disclaimer are retained beside the fixture in `RDKit_LICENSE.txt`.
