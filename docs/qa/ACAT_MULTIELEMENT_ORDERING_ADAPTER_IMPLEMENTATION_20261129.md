# ACAT multi-element ordering adapter — implementation record

**PR:** [#32](https://github.com/Tuzhidingdong/Computation--pipeline/pull/32)  
**Branch:** `feat/acat-multielement-ordering-adapter-20261129`  
**Status:** Implementation and exact-HEAD hosted CI passed. Independent Agent C review is requested and pending. PR remains Draft/open/unmerged.

## Scope

This optional adapter adds a distinct multi-element finite-cluster ordering capability. It accepts an existing, SHA-verified ASE seed structure and explicit eligible site indices, and calls ACAT's public `acat.build.ordering.SymmetricClusterOrderingGenerator`. It does not create seed geometry, infer site occupancy, relax coordinates, rank energies, assemble a support, or approve a scientific model.

The existing unary ASE route is unchanged and remains usable without ACAT. Multi-element recipes never fall back to the unary route.

## Runtime and dependency boundary

- Optional requirements: `requirements-optional-acat.txt` (`acat==2.0.3`); ACAT brings its ASE and NetworkX runtime dependencies. No global NumPy downgrade is imposed.
- The capability route is registered as `multi-element cluster ordering`; it reports unavailable when ACAT, its public API, or the compatible NumPy runtime is absent.
- ASAP3 is not installed or imported. Only ACAT's geometry-based symmetry modes are accepted: spherical, cylindrical, planar, mirror-planar, circular and mirror-circular. Chemical, geometrical and concentric modes are excluded because their code paths import ASAP3.
- ACAT 2.0.3 uses the removed `numpy.NINF` alias; before importing ACAT, the adapter restores only that constant as `-numpy.inf`. The optional adapter therefore does not downgrade NumPy or conflict with Pipeline/Pandas dependencies.
- Search is deterministic `systematic` only. ACAT silently switches to stochastic above 30 symmetry groups when composition is fixed, so this adapter rejects more than 30 groups before calling `run()`. It also bounds candidate output and the exact group-assignment search space. ACAT 2.0.3 `run(unique=True)` aliases one mutable `Atoms` instance in its deduplication list; the adapter therefore enumerates systematically with `unique=False`, then applies ACAT’s `WLGraphComparator` to independent trajectory frames. This preserves ACAT’s graph-isomorphism uniqueness semantics without the mutable-reference defect. Stochastic sampling is not enabled.

## Provenance and validation

The adapter records the seed Artifact ID/SHA, ACAT/ASE/NetworkX/NumPy versions, public generator class/API, symmetry/cutoff, eligible site indices, exact integer target composition, eligible-site composition, symmetry groups mapped back to original seed atom indices, deterministic run mode, candidate ordering and atom-identity mapping. Non-eligible atoms are unchanged.

Each candidate is checked for exact total and eligible-site composition, unchanged atom count, Cartesian coordinates, cell and PBC, fixed-site elements, and a complete unique atom identity mapping. The standard structure-generation adapter then writes immutable candidate extxyz files, reads them back, computes SHA-256 and writes the normal structure-generation receipt. Exact retries reuse a verified receipt; mismatched or incomplete output directories fail closed.

## Synthetic integration fixture

CI uses a synthetic Ni6 seed template and asks ACAT to enumerate exact Ni3Pt3 orderings. This is not a CORR model, not a Cu/Sn structure proposal, and not a scientific model validation. The workflow uploads the generated structures and hash manifest as `acat-multielement-ordering-synthetic`.

## Verification

**Exact tested implementation HEAD:** `5341a9922ce5b4e3006d52828b5f190c5b862d85`  
**Hosted GitHub Actions:** [Run 46272502647 — SUCCESS](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46272502647)  
**PR:** #32 remains Draft / open / unmerged.

All workflow steps completed successfully, including the optional dependency install (`pip check` reported no broken requirements), the ACAT integration, the existing project E2E groups, full pytest, and compileall.

| Verification | Exact result |
|---|---:|
| Unary ASE finite-cluster focused regressions | 8 passed, 10 deselected, 4 warnings, 3 subtests passed |
| ACAT public-API ordering + synthetic ModelRecipe persistence/retry | 8 passed, 3 subtests passed |
| Scientific Planning E2E | 6 passed |
| SourcePreprocessor regressions | 4 passed |
| Literature acquisition | 33 passed |
| Scientific reasoning engine | 24 passed |
| Project Pipeline E2E | 3 passed |
| Task 4B joint E2E | 6 passed, 11 subtests passed |
| ModelRecipe Planner + Project Model Flow | 40 passed, 1 warning, 14 subtests passed |
| Full repository pytest | **384 passed, 4 skipped, 6 warnings, 143 subtests passed** |
| `python -m compileall -q pipeline_contracts tests examples` | success |

The four full-suite skips are explicit environment/fixture boundaries: one ACAT artifact-export test is rerun without its artifact-directory environment variable; two live upstream integrations require owner-approved `CHEM_SCI_TOOLKIT_SOURCE_ROOT` / `DATA_ANALYSIS_SOURCE_ROOT`; and the real Data_analysis PR11 checkout/custody integration is intentionally not substituted with a Mock. The separate live Data_analysis PR11 integration step also reports one skip for its missing approved checkout. No real CORR structure, DFT, CP2K or HPC calculation was run.

### Exact synthetic artifact evidence

CI artifact: [`acat-multielement-ordering-synthetic`](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46272502647/artifacts/15315215301)  
Artifact ID: `15315215301`  
Uploaded archive SHA-256: `5c0dedb3316ce7abcef8050793edd092a63851a4ab1e61a8ed82d30a73559121`  
Manifest SHA-256: `37ca7db6aaee62057c5406730ffdea17677054dce5e0a05d002b2f9c5474d6d6`  
Seed template SHA-256: `c74410c1db1f1fa294ae1a0d45ab3378885159429bab5915452080dbdaa16acb`  
Structure-generation receipt SHA-256: `0498335cc728ef38667cf17daeb99651dc94f97ee97bae1b17e48d45cd53ee58`

Four distinct synthetic Ni3Pt3 candidates (6 atoms each) were generated and read back successfully:

| Candidate ID | extxyz SHA-256 |
|---|---|
| `acat-ordering-96ab33c5c575803d` | `e136498fecfabe83b868bc81568a5c2046805e645db2bb69dd74e46536cb65a9` |
| `acat-ordering-5ecfc9f2a1598edc` | `03c5c9df2c4b549039e4060d03c5ace40b938aa1edf7456478eb25635517aaf6` |
| `acat-ordering-7b5f3255faa3a6de` | `61660a4ecf282f9104fa2374bf742849e8a7a9e97f8074fb3128a51c8cd2ded9` |
| `acat-ordering-8315d03c622d55c3` | `9e8226a9c44b74003cadb93a14f2321239b2dec36c79ea6c0909645655682e06` |

Each candidate has exactly 3 Ni and 3 Pt atoms, 6 stable seed atom IDs, unchanged coordinates/cell/PBC, fixed-site and composition checks passing, and final extxyz read-back marked PASS. The seed and all four candidates are synthetic software fixtures only; they are not CORR project structures or scientific recommendations.

The exact implementation SHA above was tested before this report-only evidence update. The subsequent report commit changes documentation only; it does not change source code, tests, dependencies, workflow or generated artifacts.

## External API/license references

- ACAT 2.0.3 public ordering API and accepted symmetry modes: https://asm-dtu.gitlab.io/acat/build.html
- ACAT 2.0.3 ordering implementation: https://asm-dtu.gitlab.io/acat/_modules/acat/build/ordering.html
- ACAT package metadata and LGPLv3 license: https://pypi.org/project/acat/
- Existing ASE structure adapter and LGPL boundary are reused; no third-party source is copied into this repository.
