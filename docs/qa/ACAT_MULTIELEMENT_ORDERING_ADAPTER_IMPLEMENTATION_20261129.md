# ACAT multi-element ordering adapter — implementation record

**PR:** [#32](https://github.com/Tuzhidingdong/Computation--pipeline/pull/32)  
**Branch:** `feat/acat-multielement-ordering-adapter-20261129`  
**Status:** Implementation committed; exact-HEAD hosted CI and independent Agent C review are pending. PR remains Draft/open/unmerged.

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

- Unary ASE finite-cluster regressions run before installing the optional ACAT package.
- ACAT-specific tests exercise the actual public generator API, exact composition, deterministic systematic mode, ACAT WL-graph uniqueness on independent frames, optional-route failure, input SHA validation, bounded search, candidate readback and idempotent receipt reuse.
- Full pytest and compileall run in the repository contract workflow after the ACAT integration tests.
- Exact tested implementation SHA, workflow URL, candidate artifact hashes, and test counts will be appended after the hosted run completes.

## External API/license references

- ACAT 2.0.3 public ordering API and accepted symmetry modes: https://asm-dtu.gitlab.io/acat/build.html
- ACAT 2.0.3 ordering implementation: https://asm-dtu.gitlab.io/acat/_modules/acat/build/ordering.html
- ACAT package metadata and LGPLv3 license: https://pypi.org/project/acat/
- Existing ASE structure adapter and LGPL boundary are reused; no third-party source is copied into this repository.
