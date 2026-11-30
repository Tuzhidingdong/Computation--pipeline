# STK Paddlewheel 2026.10.25.0 — Windows API compatibility acceptance

Issue: `Tuzhidingdong/Computation--pipeline#71` (tester-only). No Pipeline/Data_analysis source, test, config, dependency or PR change; no CP2K/DFT/HPC; no CORR structure was built and no paddlewheel geometry was inferred from CORR formulas.

## 0. Disposition

**PASS WITH SCOPE LIMITS.** The pinned public STK `Paddlewheel` API runs on this Windows workstation with synthetic inputs. A dinuclear complex was constructed with two metal BuildingBlocks and four explicit bidentate ligand BuildingBlocks; dative metal–N bonds, stable atom identity, deterministic replay and ASE extxyz read-back were verified. Heterogeneous metal/ligand assignment works. An explicitly attached axial H2O ligand is **not representable** by the public vertex map (exact error recorded). This is API compatibility evidence only, not CORR chemistry validation or approval.

## 1. Environment

- Windows 10 Enterprise G, build 19044
- Python executable: `F:\cp2k practical\outputs\cp_issue71_20261130\venv311\Scripts\python.exe`, CPython 3.11.10 (clean venv created from the machine's existing CPython 3.11; no existing environment altered)
- pip 24.0; pytest not required for this probe
- Installed by `pip install stk==2026.10.25.0`: stk 2026.10.25.0, ASE 3.30.0 (added for extxyz export/read-back), RDKit 2026.9.2, NumPy 2.4.6, SciPy 1.17.1, pandas 3.1.1, networkx 3.6.1, pymongo 4.20.2, polars 2.2.0, MCHammer 2026.10.21.0, SpinDry 2026.10.21.0
- `pip check`: `No broken requirements found.`
- Network/package resolution: PyPI JSON `https://pypi.org/pypi/stk/2026.10.25.0/json` reachable; both release artifacts downloaded.

## 2. Artifact hashes, license and provenance

| Artifact | SHA-256 |
|---|---|
| `stk-2026.10.25.0-py3-none-any.whl` | `a7eb6c42debb72d21e3889dc8a8a759e6ff76c6b47ff67d9504e1fa2b8ab1201` |
| `stk-2026.10.25.0.tar.gz` | `fa3bdc7f7df54256821ffc1fd655e3c16eec6e1d18199a2b38b5cfe63750316f` |

Both hashes match PyPI release-file digests. Installed license file:
`venv311/Lib/site-packages/stk-2026.10.25.0.dist-info/licenses/LICENSE`, SHA-256 `4a6da3c2cf255cf721c0674f3e0a73dff8674a2aa33d06c7e9f840b05a59937f`, text begins `Copyright (c) 2018 Lukas Turcani, Jelfs Materials Group, stk contributors` and is the MIT permission notice. PyPI metadata lists license file `LICENSE`; `license_expression` is null.

Source/tag correspondence: installed `stk` package has 290 `.py` files; 289 are byte-identical to the files under `src/stk/` in the pinned sdist. The only difference is the wheel-generated `_version.py` (installed SHA `7b5b8164…`, sdist SHA `68fd5510…`), which is expected build metadata and not an upstream source divergence.

**Provenance distinction:** the PyPI JSON for this release contains no `attestations` field (and no build provenance). SHA-256 equality identifies the downloaded bytes only; it is **not** a claim that the release has PyPI-attested provenance.

## 3. Official API used

Read from `https://stk.readthedocs.io/en/stable/_autosummary/stk.metal_complex.Paddlewheel.html` and `.../stk.metal_complex.MetalComplex.html`:

- `stk.metal_complex.Paddlewheel(metals, ligands, reaction_factory=None, ...)`.
- Metal BuildingBlocks require at least four functional groups; ligand BuildingBlocks require exactly two functional groups.
- Vertex map for `dict` input: `metals: (0, 1)`, `ligands: (0, 1, 2, 3)`.
- Default `reaction_factory` is `stk.DativeReactionFactory`, producing only dative bonds.

## 4. Synthetic homogeneous test (`SYNTHETIC_TEST_FIXTURE_NOT_CORR`)

Inputs: two `stk.BuildingBlock` metals built from `[Fe+2]` with four `stk.SingleAtom(stk.Fe(0, charge=2))` functional groups each; four identical bidentate ligands `C=NC/C=N/Br` with the two documented `stk.SmartsFunctionalGroupFactory` patterns (`[#6]~[#7X2]~[#35]` bonder atom 1, `[#6]~[#7X2]~[#6]` bonder atom 1). Metals mapped to vertices 0 and 1, ligands to vertices 0–3. No optimizer, no MCHammer, no geometry guess from CORR.

| Check | Result |
|---|---|
| Atom count | 46 |
| Element counts | Fe 2, C 12, N 8, Br 4, H 20 |
| Bonds | 48 total; 8 dative bonds, all metal–N, bond order `9` |
| Canonical atom IDs | unique, range `0..45`; building-block ID array present |
| Deterministic replay | second identical construction produced identical extxyz SHA and identical ID range |
| ASE export | ASE `Atoms` built from public STK `get_atoms()`, `get_position_matrix()`, `get_atom_infos()`, `get_canonical_atom_ids()`; `cell=[0,0,0]`, `pbc=False`; arrays `stk_canonical_atom_id` and `stk_building_block_id` |
| ASE extxyz read-back | 46 atoms; symbols match; PBC `[False,False,False]`; zero cell; finite positions; max coordinate delta `4.89e-09 Å`; both ID arrays preserved and identical |
| Seed extxyz SHA-256 | `1c3af42fd17578a9513cba9268a73541e56d692f8a16f93bcb9665517a27b795` |

## 5. Heterogeneous assignment test

Metals: Fe on vertex 0, Cu on vertex 1 (two different metal BuildingBlocks). Four **different** bidentate ligand BuildingBlocks on vertices 0–3 (`C=NC/C=N/Br`, `C=NC(C)/C=N/Br`, `C=NC/C(C)=N/Br`, `C=NC(C)/C(C)=N/Br`).

| Check | Result |
|---|---|
| Atom count | 58 |
| Element counts | Fe 1, Cu 1, C 16, N 8, Br 4, H 28 |
| Bonds | 60 total; 8 dative metal–N bonds of order 9 |
| Canonical atom IDs | unique, range `0..57` |
| ASE read-back | 58 atoms; symbols match; PBC false; zero cell; finite; max coordinate delta `4.91e-09 Å`; ID arrays preserved |
| Seed extxyz SHA-256 | `528f5260fb3728c1e61eac6c730436518663e74f08fe816ab2441876a4ed2c23` |

## 6. Axial H2O attempt

Using only the public vertex map, an extra single-site water BuildingBlock was assigned to ligand vertex 4:

```
ligand_map[water] = (4,)
stk.ConstructedMolecule(topology_graph=stk.metal_complex.Paddlewheel(...))
→ IndexError: tuple index out of range
```

This confirms the public Paddlewheel topology exposes only the four equatorial ligand vertices (0–3); there is no axial site in this API. No approximate axial position was invented and no site was substituted.

## 7. Evidence files

- `REPORT.md` (this report), `acceptance_summary.json`
- `logs/pip_install_stk.txt`, `logs/pip_check.txt`, `logs/stk_probe.txt`
- `stk_probe_results.json`, `source_correspondence.json`
- `artifacts/homogeneous/seed.extxyz`, `artifacts/homogeneous_repeat/seed.extxyz`, `artifacts/heterogeneous/seed.extxyz`
- `scripts/stk_paddlewheel_probe.py`, `scripts/source_correspondence.py`

## 8. Boundaries

No real CORR structure, coordinate, formula-derived geometry, DFT, CP2K, HPC, Slurm or scientific approval. No product source or PR branch modified; no merge. The generated structures are explicitly labelled synthetic API fixtures.
