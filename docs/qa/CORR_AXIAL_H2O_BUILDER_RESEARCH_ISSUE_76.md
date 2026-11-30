# Issue #76 — Reusable STK axial H2O builder path

**Status:** API research and isolated synthetic prototype complete; hosted real-STK acceptance passed (4 tests; see exact run and artifact links below).  
**Scope:** synthetic fixtures only. No CORR coordinates or real structure are generated. No Pipeline lifecycle/generic core changes.

## Executive disposition

**Disposition A (API-level, subject to the committed hosted acceptance): STK exposes a documented custom-metal-topology extension point that can represent an independently declared axial monodentate ligand without changing or mutating `stk.metal_complex.Paddlewheel`.**

This is not a production-readiness statement. The prototype is intentionally not wired into the production Builder. Real CORR use remains blocked until source evidence supplies the metal/ligand identities, protonation/charge, donor IDs, axial target metal, axial site geometry, coordination constraints and atom mapping.

## 1. What is established about the existing Paddlewheel API

The pinned public API is `stk.metal_complex.Paddlewheel(metals, ligands, ...)`. Its documented vertex map is exactly:

- metal vertices: `(0, 1)`;
- bidentate ligand vertices: `(0, 1, 2, 3)`;
- metal BuildingBlocks: at least four functional groups;
- ligand BuildingBlocks: two functional groups.

The prior Windows acceptance on Issue #71 reproduced the out-of-range failure when a water BuildingBlock was assigned to ligand vertex 4. This is an API topology limit, not a Windows-specific installation issue. Do not add a fifth assignment to `Paddlewheel`, drop the water, or change its private internals.

## 2. Public STK extension point found

STK's official “Creating New Topology Graphs with Existing Vertices” example demonstrates subclassing `stk.metal_complex.MetalComplex` and defining topology prototypes using public classes:

- `stk.metal_complex.MetalVertex`;
- `stk.metal_complex.BiDentateLigandVertex`;
- `stk.metal_complex.MonoDentateLigandVertex`;
- `stk.Edge`.

The documented `MetalComplex` constructor accepts per-vertex mappings for both metal and ligand BuildingBlocks. The extension points `_metal_vertex_prototypes`, `_ligand_vertex_prototypes`, and `_edge_prototypes` are class attributes shown in STK's official custom-topology example. The prototype uses those documented subclass hooks; it does not import `stk._internal`, modify STK source, or mutate the Paddlewheel class.

### Prototype mapping

| STK vertex role | Ligand slot index (mapping key) | Global vertex ID | Assignment |
|---|---:|---:|---|
| Metal | — | 0 | Cu BuildingBlock; 4 equatorial edges |
| Metal | — | 1 | Sn BuildingBlock; 4 equatorial + 1 axial edge |
| Bidentate ligand | 0 | 2 | neutral variant; Cu + Sn |
| Bidentate ligand | 1 | 3 | deprotonated variant; Cu + Sn |
| Bidentate ligand | 2 | 4 | neutral variant; Cu + Sn |
| Bidentate ligand | 3 | 5 | deprotonated variant; Cu + Sn |
| Monodentate ligand | 4 | 6 | separate H2O BuildingBlock, O donor; selected Sn site only |

Important STK API distinction: the `ligands={building_block: (index,)}` mapping uses the position in `_ligand_vertex_prototypes` (slot index), not the vertex object's global `id`. The four bidentate slots are 0–3 but their global IDs are 2–5; axial water maps through slot 4 while its `MonoDentateLigandVertex` has global ID 6. The prototype and its atom provenance sidecar preserve both values separately.

The selected metal's synthetic BuildingBlock exposes five `stk.SingleAtom` functional groups; the other exposes four. Each equatorial chelate has two explicitly selected donor atoms exposed as `stk.GenericFunctionalGroup` functional groups. Water is a separate BuildingBlock with one explicitly selected oxygen donor. The reaction factory maps metal/donor pairs to dative bond order 9.

### Actual public API calls in the committed prototype

```python
metal_v = stk.metal_complex.MetalVertex(vertex_id, position)
equatorial_v = stk.metal_complex.BiDentateLigandVertex(vertex_id, position)
axial_v = stk.metal_complex.MonoDentateLigandVertex(4, axial_site_position)
edge = stk.Edge(edge_id, metal_v, ligand_v)

class SourceDrivenAxialMetalComplex(stk.metal_complex.MetalComplex):
    _metal_vertex_prototypes = (metal0, metal1)
    _ligand_vertex_prototypes = (*four_equatorial_vertices, axial_vertex)
    _edge_prototypes = tuple(explicit_edges)

graph = SourceDrivenAxialMetalComplex(
    metals={cu_block: (0,), sn_block: (1,)},
    ligands={
        neutral_ligand_0: (0,),
        deprotonated_ligand_1: (1,),
        neutral_ligand_2: (2,),
        deprotonated_ligand_3: (3,),
        water_block: (4,),
    },
    reaction_factory=stk.DativeReactionFactory(
        stk.GenericReactionFactory(
            bond_orders={frozenset({stk.GenericFunctionalGroup, stk.SingleAtom}): 9}
        )
    ),
)
constructed = stk.ConstructedMolecule(topology_graph=graph)
```

This is a topology adapter, not a geometry engine. All metal positions, four equatorial ligand-vertex positions, selected metal vertex, unit axial vector and absolute axial site position are explicit inputs. The prototype validates that the axial site lies on the declared vector from the selected metal. It will reject missing, non-finite, non-unit or contradictory inputs. It does not calculate an axial site from a formula or ligand count.

The four equatorial and one axial sites in the test fixture are deliberately synthetic. Their distances/angles are not proposed as chemically valid SnCu-20 geometry. No geometry optimizer is invoked in this API-compatibility test.

## 3. Real-library prototype and acceptance checks

Files on this branch:

- `projects/corr_dft_v4_1/model_plugin/axial_stk_prototype.py`
- `tests/test_corr_axial_stk_prototype.py`
- `requirements-corr-axial-stk.txt`
- `.github/workflows/corr-axial-stk-prototype.yml`

The real STK test builds:

1. Two different metal BuildingBlocks: Cu and Sn.
2. Four equatorial bidentate BuildingBlocks from two explicitly different synthetic ligand/protonation variants: neutral `NCCN` and dianionic `[NH-]CC[NH-]`.
3. A fifth, separate H2O BuildingBlock whose oxygen atom is explicitly selected as the monodentate donor.
4. An axial edge connected to metal vertex 1 (Sn), not to an inferred or default metal.
5. A complete STK `AtomInfo` mapping for each output atom, carrying the source BuildingBlock, local source atom index, placement ID, declared building-block identity, role and element.
6. A coordination sidecar with all eight equatorial dative edges plus the single axial Sn–O edge.
7. ASE extxyz write/read validation, checking atom count, elements, finite coordinates, source-ID arrays, `pbc=False` and zero cell.
8. A repeat construction from the same inputs, bounded to a maximum positional delta of `1e-7 Å`.

The output and sidecar are marked `SYNTHETIC_TEST_ONLY_NOT_CORR`, `production_ready=false`, and `scientific_validity=NOT_ASSESSED_SYNTHETIC_API_TEST_ONLY`. These tests cannot approve a model or register a project candidate.

**Hosted real-library acceptance: PASS on the exact PR head.** The dedicated workflow used the real pinned STK wheel (no mocks), verified its SHA-256 before installation, ran all four focused tests, compiled the module/tests and uploaded the three-file evidence artifact.

- PR-head commit: `280a658083a7597f7f46a33ce88364ceba1a201b`
- GitHub Actions run: https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46372861134 — conclusion `success`
- Test step: `4 passed in 3.41s`; compile step: success; artifact upload: success.
- Evidence artifact: https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46372861134/artifacts/15354843404
- Artifact SHA-256: `874e3cfeb38ec5eda8c6e49eb7b48b7d0a4c6d78f740fc7c0ef28e99a6200e0a`

Measured synthetic fixture output: 49 atoms (`C8H30CuN8OSn`), total formal charge 0, four equatorial bidentate placements with two ligand/protonation variants, one independent axial H2O attached to the explicitly selected Sn vertex, nine dative coordination edges, and 49/49 source atom mappings. ASE extxyz read-back retained all 49 atoms, all identity arrays, finite coordinates, `pbc=False` and a zero cell; maximum coordinate read-back difference was (4.99\times10^{-9}\) Å. Repeating the same construction gave a maximum positional difference of 0.0 Å. All these values belong to a synthetic API fixture only and are not chemical validation or a CORR model result.

## 4. Package version, license and provenance

| Item | Value |
|---|---|
| Package | `stk` |
| Version | `2026.10.25.0` |
| Upstream tag | `v2026.10.25.0` |
| Upstream tag commit | `40224afeb9ecabfcbb4c420235d5171cd2b2e086` |
| License | MIT |
| Python | `>=3.11` per pinned package metadata |
| PyPI wheel | `stk-2026.10.25.0-py3-none-any.whl` |
| Wheel SHA-256 | `a7eb6c42debb72d21e3889dc8a8a759e6ff76c6b47ff67d9504e1fa2b8ab1201` |

The pinned wheel SHA matches the published PyPI file digest and the prior Windows acceptance. That is a downloaded-byte integrity check, not a build attestation. The prior Windows package audit found no PyPI attestations for this release; do not claim publisher/build provenance that was not published. The workflow verifies the wheel bytes before installation.

ASE is separately pinned to `3.30.0` for the export/read-back test. STK itself does not provide this prototype's ASE metadata contract; the adapter constructs ASE `Atoms` from STK's public atom/position/AtomInfo outputs and keeps the full coordination graph in a JSON sidecar.

## 5. Alternative checked: molSimplify

The current public molSimplify repository was inspected, including `molSimplify.__main__.run_build_complex`, the enhanced-generation call and its package metadata.

- Its public feature overview explicitly describes “any coordination geometry + mononuclear metal center”. It has a useful coordination-complex generator, custom ligands, multiple ligand entries and explicit `--usercatoms` support.
- The current enhanced CLI exposes a scalar `--metal`, `--ox`, `--spin` and `--geometry`, then passes the scalar metal to `generate_complex(..., metals=pargs.metal, ...)`. It does not demonstrate STK-style per-metal-vertex mapping of distinct Cu and Sn BuildingBlocks.
- The examined public interface does not establish a complete per-output-atom BuildingBlock/placement provenance map or a native ASE export contract for this mixed-metal topology. Those would need additional adapter work and validation.
- The project metadata identifies version `v2.0.0` and a repository `LICENSE`; the CLI source carries a GPL version 3-or-later notice. Check exact license obligations against the pinned commit before adding it as a runtime dependency.

Conclusion: molSimplify is a legitimate reusable tool for mononuclear coordination-complex generation and is worth retaining for that class of task, but it is not the most direct reusable API for this exact heterometal dinuclear topology. STK already offers the exact multi-metal/multi-ligand mapping and a documented custom-topology subclass path.

## 6. What real CORR evidence must exist before production use

A future real recipe must not be assembled from the synthetic values in this prototype. It must carry the following source-bound inputs:

1. **Topology identity:** evidence that the target is the proposed dinuclear connectivity (and specifically whether the equatorial core is a Paddlewheel-like motif). Formula, composition or visual similarity alone is insufficient.
2. **Metal sites:** source atom IDs, Cu/Sn element identity, formal charge/oxidation-state assignments and the mapping of each metal to its topology vertex.
3. **Four equatorial ligands:** each molecular graph/SMILES or source structure, explicit protonation state and formal charge, exact donor atom IDs, and a complete atom-identity map including hydrogen atoms if present.
4. **Axial water:** evidence that H2O is present, its role as an axial ligand, the exact target metal atom/site, the oxygen donor atom ID, and whether the water hydrogens are retained/protonated as represented.
5. **Coordinates and constraints:** metal positions or a documented topology frame; explicit axial direction and site position (or source-backed vector plus a source-backed distance); equatorial site/topology coordinates; coordination and covalent distance bounds. Every geometry field must cite an EvidenceRef locator or an approved, hash-pinned DecisionRecord.
6. **Identity and export:** stable source atom IDs for all atoms, unique placement identities, explicit coordination-edge endpoint IDs, expected composition/charge/multiplicity, and the correct cell/PBC semantics for the actual finite or periodic system.

EvidenceRefs must preserve source URI, SHA-256, locator and scope. If the source does not resolve the axial metal/site or the orientation/distance, the Builder must stop and request a scientific DecisionRecord; it must not invent a vector, choose the “nearest” metal, or quietly omit water.

## 7. Reproduction commands and hosted run record

The focused hosted command is:

```bash
python -m pip download --no-deps --only-binary=:all: --dest "$RUNNER_TEMP/stk-wheelhouse" "stk==2026.10.25.0"
sha256sum --check
python -m pip install -r requirements-corr-axial-stk.txt pytest
python -m pytest -q tests/test_corr_axial_stk_prototype.py
python -m compileall -q projects/corr_dft_v4_1/model_plugin/axial_stk_prototype.py tests/test_corr_axial_stk_prototype.py
```

The hosted run above is the reproducible acceptance record for the exact PR head. The downloadable artifact contains `acceptance.json`, `synthetic_axial_h2o.extxyz`, and `synthetic_axial_h2o_topology.json`. No local execution result is implied or claimed.

## 8. Safety and scope

- No CORR coordinates or real CORR structure generated.
- No claim that SnCu-20 is a Paddlewheel.
- No real source recipe, decision approval, candidate registration or production readiness.
- No modification to PR #72 COD connector, PR #73 STK Paddlewheel provider, PR #74 Windows evidence, PR #37 baseline or `main`.
- No generic Pipeline lifecycle/core edits.
- No CP2K, DFT, HPC, Slurm or calculation submission.
- Keep this delivery Draft and unmerged.

## Sources

- STK custom topology example: https://stk.readthedocs.io/en/stable/basic_examples.html
- STK `MetalComplex` public API: https://stk.readthedocs.io/en/stable/_autosummary/stk.metal_complex.MetalComplex.html
- STK Paddlewheel vertex contract: https://stk.readthedocs.io/en/stable/_autosummary/stk.metal_complex.Paddlewheel.html
- STK `MonoDentateLigandVertex`: https://stk.readthedocs.io/en/stable/_autosummary/stk.metal_complex.MonoDentateLigandVertex.html
- molSimplify public CLI: https://github.com/hjkgrp/molSimplify/blob/main/molSimplify/__main__.py
- molSimplify feature summary: https://molsimplify.mit.edu/about.html
- molSimplify package metadata: https://github.com/hjkgrp/molSimplify/blob/main/pyproject.toml
