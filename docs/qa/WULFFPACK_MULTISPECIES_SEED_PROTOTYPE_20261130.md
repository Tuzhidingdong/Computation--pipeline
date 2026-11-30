# Lane G QA — WulffPack multi-species SingleCrystal prototype

**Date:** 2026-11-30  
**Baseline:** PR #37 integration HEAD 8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c  
**Branch:** feat/wulffpack-multispecies-seed-prototype-20261130  
**Scope:** one isolated provider module, its real-upstream tests, one optional requirements file, and this QA record.  
**Production registration:** PROTOTYPE_NOT_REGISTERED — intentionally not imported by structure/__init__.py and not added to any Registry, Planner or adapter.

## 1. What this prototype proves (and does not prove)

The provider calls the published WulffPack SingleCrystal constructor with a caller-supplied ASE primitive cell, Miller-index surface energies, approximate atom target and tolerances. It then obtains particle.atoms, writes an ASE extxyz, reads it back with ASE and checks:

- the synthetic ordered binary basis has two different elements and explicit lattice/basis coordinates;
- source basis identities are assigned before atomistic tiling and survive output/read-back;
- the output retains both basis identities and element labels;
- output positions are finite, output cell/PBC are non-periodic, and species/coordinates/cell/PBC/identity array survive extxyz read-back;
- a repeated run with identical inputs/runtime emits identical structure and manifest SHA-256;
- the input ASE object is not mutated.

The current mapping intentionally supports only one primitive basis site per element. A basis with repeated sites of the same element is rejected before creating output because the standardization/reordering path does not yet give this prototype an unambiguous per-site provenance map. It is a fail-closed scope limit, not evidence that all ordered alloy bases are supported.

natoms is documented as an approximate volume target. Tests record the actual atom count; no exact-size promise is made. The API creates a geometry candidate only. It does not calculate surface energies, relax atoms, assign topology/bonds, establish scientific suitability, register an Artifact, approve/freeze a model, or create a CalculationPlan.

## 2. Pinned package set and published artifact checksums

The optional environment is pinned in requirements-wulffpack-prototype.txt:

| Distribution | Pin | License | Python floor | Release |
|---|---:|---|---:|---|
| WulffPack | 1.5 | MPL-2.0 | 3.9 | 2025-07-30 |
| ASE | 3.30.0 | LGPL-2.1-or-later | 3.11 | 2026-11-27 |
| spglib | 2.8.0 | BSD-3-Clause | 3.11 | 2026-10-10 |
| NumPy | 2.3.5 | BSD-3-Clause | 3.11 | 2025-11-16 |

The reference artifacts below are from PyPI release-file metadata. SHA-256 values identify the exact downloaded bytes; they are not statements that the bytes were downloaded in this authoring environment.

| Package artifact | SHA-256 | PyPI provenance |
|---|---|---|
| wulffpack-1.5-py3-none-any.whl | 6e9e8935aafba19682c8985d47aebcee6d26d44d3b5377990dfdf0fe32b14a56 | Not supplied by PyPI |
| wulffpack-1.5.tar.gz | 96ebb2977e4f66e574a4256e1eeb565ac138847a15f3a60007d2d34fbeb63315 | Not supplied by PyPI |
| ase-3.30.0-py3-none-any.whl | 09b3d209e8da4304af1102e1b9a5a62a12fb973e6a4cc2f5b4dec553e37301b2 | Not supplied by PyPI |
| spglib-2.8.0-cp311-cp311-win_amd64.whl | f169a0c195013ccbca02df1b0ed0ed16d362e083c45229090c0c96ec2e155d97 | PyPI publish attestation present |
| spglib-2.8.0-cp311-cp311-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl | 018f1ffb204983af8140ae6542748242692cf56121651baced627893d04bae5f | PyPI publish attestation present |
| numpy-2.3.5-cp311-cp311-win_amd64.whl | a414504bef8945eae5f2d7cb7be2d4af77c5d1cb5e20b296c2c25b61dff2900c | PyPI publish attestation present |
| numpy-2.3.5-cp311-cp311-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl | 8cba086a43d54ca804ce711b2a940b16e452807acebe7852ff327f1ecd49b0d4 | PyPI publish attestation present |

WulffPack PyPI metadata links to the official documentation/site and developer repository on GitLab. PyPI lists MPL-2.0 and both sdist/wheel checksums, but the 1.5 files have no PyPI attestations. ASE 3.30.0 likewise has no PyPI provenance. spglib 2.8.0 and NumPy 2.3.5 publish attestations. A published checksum proves downloaded-file identity, not source-to-wheel correspondence. The WulffPack/ASE release source correspondence and license-file contents remain explicit local QA evidence to capture before any production dependency adoption.

The optional set is not part of base/runtime requirements. Python 3.11 is the common pinned test runtime used by the repository's current contract workflow.

## 3. Real-upstream acceptance commands

Run from the repository root in a clean CPython 3.11 virtual environment:

~~~bash
python -m venv .venv-wulffpack
# Windows:
.venv-wulffpack\Scripts\activate
# Linux/macOS:
source .venv-wulffpack/bin/activate

python -m pip install --upgrade pip
python -m pip install -r requirements-wulffpack-prototype.txt
python -m pip show wulffpack ase spglib numpy
python -m pytest -q tests/model_plugins/structure/test_wulffpack_provider.py
python -m compileall -q pipeline_contracts/model_plugins/structure/wulffpack_provider.py tests/model_plugins/structure/test_wulffpack_provider.py
~~~

The test imports installed WulffPack and calls it twice on a synthetic B2 CuNi primitive cell. It is not a Mock and does not invoke a Pipeline Registry. The test skips live API cases if optional packages are absent; a skipped run is not an acceptance pass.

For artifact-source verification, download the pinned wheels and compare SHA-256 against the table above. On Windows use Get-FileHash -Algorithm SHA256; on Linux/macOS use sha256sum. Inspect installed distribution metadata and WulffPack sdist/wheel license files; record filenames, hashes, license text/path and whether PyPI attestations can be verified. Do not claim WulffPack publish provenance where PyPI marks it absent.

## 4. Acceptance disposition

**Implementation status:** provider and tests are authored on the isolated Lane G branch.  
**Real WulffPack execution status:** pending a dependency-enabled host run; this authoring runtime has no ASE/WulffPack/spglib installation and cannot reach the package index. No Mock result is substituted.  
**Production capability:** remains PROTOTYPE_NOT_REGISTERED until the real test, source/license checks and independent review pass.

A failure must be reported with exact command, exit code, full traceback, installed package versions, and the smallest reproducible input. Do not replace WulffPack with a local Wulff implementation or silently widen the primitive-basis mapping scope.
