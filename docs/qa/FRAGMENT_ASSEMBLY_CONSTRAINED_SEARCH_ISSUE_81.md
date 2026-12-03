# Issue #81 — Source-backed fragment assembly and constrained global search

**Disposition:** additive reusable route implemented on an isolated branch; hosted acceptance pending observation.
**Base:** integration/manifest-prepared-input-handoff-20261130 at exact commit 8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c.
**Branch:** feat/reusable-fragment-assembly-global-search-20261130.
**Scope:** upstream API reuse and synthetic/source-backed acceptance only. No CORR-specific coordinate or topology assumptions, Artifact registration, approvals, CP2K/DFT, HPC, or Slurm.

## 1. Executive conclusion

Issue #75's complete-formula COD NO_MATCH_FOUND is not a reason to keep querying for the whole target complex. The reusable route starts from independent, checksum-pinned fragments and explicit atom mappings:

1. Parse two or more source-backed MOL/SDF fragments using STK's public BuildingBlock API.
2. Assemble a caller-declared heterogeneous metal/ligand topology graph through STK's public MetalComplex, vertex, edge, functional-group, and reaction-factory APIs.
3. Verify every source atom mapping, every source internal bond, each explicit donor-to-metal edge, and every declared coordination-distance interval.
4. Generate a bounded set of rigid-body placement variants without changing the declared donor coordinates.
5. Explore geometry with ASE MinimaHopping, Hookean distance restraints, optional fixed atoms/plane restraints, and a caller-injected ASE calculator. ASE's QuasiNewton local optimizer remains its documented MinimaHopping default.
6. Keep every sampled minimum, trajectory, log, energy/force/convergence record, topology check, identity-aligned RMSD cluster, and SHA-256 sidecar. Candidates are review-only and unapproved.

No home-grown energy model, global optimizer, fragment registry, Artifact store, or workflow engine is introduced. The source-backed STK route is opt-in and is not wired into ProjectPipeline lifecycle/CLI.

## 2. Upstream capability matrix

Status legend: **Direct** = documented upstream API is exercised by this implementation or cited acceptance; **Adaptable** = upstream capability exists but requires an explicit adapter/contract; **Unsupported** = reviewed public API does not establish the requested behavior; **Unverified** = not relied on and not claimed.

| Upstream | Fragment extraction / provenance | Fragment construction / bridging | Heterometal topology | Placement / clash | Topology preservation | Global search / local optimization | Energy model | License / version / platform / boundary |
|---|---|---|---|---|---|---|---|---|
| **STK 2026.10.25.0** | **Direct for MDL V3000 MOL/SDF** sources. BuildingBlock.init_from_file, source atom order and explicit user atom IDs are mapped through STK AtomInfo. CIF/MOL2/XYZ graph recovery is **not claimed**. Other formats need a separate audited converter and atom map. | **Direct.** BuildingBlock, with_functional_groups, MetalComplex, MetalVertex, MonoDentateLigandVertex, BiDentateLigandVertex, Edge, GenericFunctionalGroup and DativeReactionFactory. | **Direct at topology API level.** A custom MetalComplex graph accepts separate metal BuildingBlocks and explicit edges. Synthetic acceptance exercises separate Cu and Sn nodes and two bridging N,N ligand fragments; this is not a CORR structure. | STK places blocks at explicit topology vertex positions and exposes construction/geometric optimizers; these are not physical electronic-energy models. This route adds bounded rigid rotations around explicit donor axes and an ASE neighbor-list overlap screen. | **Direct checks:** every input atom maps once, each source internal edge/order survives, only declared dative edges are added, and edge distances are checked before/after optimization. | **Not an optimizer.** STK constructs the starting topology; ASE handles global exploration and local relaxation. | None supplied by STK in this route. | MIT; Python >=3.11; pinned universal wheel + SHA-256. PyPI wheel bytes are verified before install. Workflow runs hosted Ubuntu/Python 3.11; Windows/macOS acceptance is not claimed. |
| **ASE 3.30.0** | Reads/writes atomistic structures and supports custom arrays, constraints, trajectories and calculators. Source mapping remains caller responsibility and is retained here as arrays/sidecars. | **Adaptable.** Atoms is the common geometry/calculator object, not a coordination-chemistry fragment assembler. | Does not create coordination graph from heterogeneous metal/ligand chemistry. | **Direct.** Neighbor lists screen short contacts; rigid-body transforms create a bounded placement set. | **Direct restraints + post-checks.** Hookean distance restraints are installed for each declared graph edge; lower and upper bounds are checked after each minimum. Fixed atom IDs and optional plane restraints are explicit. | **Direct.** ase.optimize.minimahopping.MinimaHopping with its QuasiNewton local optimizer is used. ASE also exposes BasinHopping, but that alternative is not in this prototype. | **Injected only.** Caller supplies an ASE Calculator plus name/version/parameter map/hash. No geometry score or chemistry model is silently substituted. EMT is used only in the toy acceptance fixture. | LGPL-2.1-or-later; Python >=3.11; package version and wheel SHA are pinned. Hosted Linux acceptance only; no user-specific calculator environment is assumed. |
| **molSimplify 2.0.0** | **Direct / adaptable for analysis.** ligand_breakdown and ligand decomposition can identify ligand fragments/bridging relationships in supported complexes. Input/output identity and EvidenceRef custody need a separate adapter. | Current decorate_molecule is the supported functionalization route; older substruct_add is deprecated. Enhanced coordination-complex generation has useful ligand/control options. | **Unsupported by reviewed public builder interface.** Public generation route takes scalar metal/oxidation/spin arguments and documents mononuclear metal-center generation. Its multimetal/bridging analysis does not prove a per-metal-vertex heterometal builder. | Useful metal-complex geometry/conformer generation where its supported mononuclear inputs apply. Not used for heterometal assembly. | Ligand analysis is useful; exact Pipeline source atom provenance and required Cu/Sn per-edge topology are not demonstrated by reviewed builder API. | Not used as global optimizer. | Depends on configured molecular/force-field backends; not selected here. | v2.0.0 tag inspected; GPL-3.0. Not added as dependency or copied. Upstream https://github.com/hjkgrp/molSimplify; DOI https://doi.org/10.1021/acs.jcim.5c02733 |
| **NaviCatGA 0.1** | Chromosomes may be SMILES/XYZ/component representations; provenance contract is application-defined. | **Adaptable.** Its contract expects an application-provided assembler and fitness function. | Not a heterometal structure builder by itself. Could search combinations only after a validated assembler/topology contract exists. | GA explores component combinations; geometric placement/relaxation is the assembler's responsibility. | Application must reject topology-invalid chromosomes; no Pipeline atom map is automatic. | **Direct for higher-level genetic search**, not a molecular geometry optimizer. Deferred until deterministic STK+ASE route is stable/bounded. | Fitness is caller supplied. | MIT; upstream version 0.1; generic Python setup.py. Upstream https://github.com/lcmd-epfl/NaviCatGA |
| **Architector** | Structure inputs/ligand specification are supported for its own generation flow; no source-EvidenceRef mapping contract equivalent to this Pipeline is claimed. | Useful coordination-complex/conformer construction. | **Unsupported for target requirement.** Reviewed public configuration selects one core.metal; not a demonstrated distinct Cu/Sn per-vertex builder. | Applicable for supported complex geometry/conformer generation. Not used for mixed-metal graph assembly. | Not established for required source-atom provenance and explicit multi-metal topology. | Not used as global search engine. | Its configured backend is not treated as a CORR energy-ranking solution. | BSD-3-Clause; setup.py lists ASE, NumPy, py3Dmol, pynauty, SciPy, pandas, mendeleev; version is Versioneer-generated. Upstream https://github.com/lanl/Architector |
| **CREST 3.0 / xTB** | Starts from an existing molecular structure; not a fragment-source registry or metal-complex assembler. | Not a fragment assembler. | Not accepted as a heterobimetal coordination builder for this issue. | Useful conformer/rotamer sampling after a valid starting structure exists. | Supports geometric constraints/restraints, but strong restraints can bias/distort sampling; topology must be checked independently. | **Adaptable as later conformational sampler**, not used in implementation. | xTB semiempirical energy; transition-metal applicability and topology/coordination stability must be demonstrated case by case. No energy ranking is accepted here. | CREST 3.0 (released 2024-03-21); GPL-3.0 COPYING. Upstream https://github.com/crest-lab/crest |

### Interpretation and reuse decisions

- Implementation uses STK and ASE directly rather than copying upstream algorithm source.
- PR #77's custom STK Cu/Sn axial topology prototype was reviewed as an API reference, but this branch starts from the Issue-mandated baseline and does not read from or modify PR #77.
- molSimplify decomposition and decorate_molecule remain useful future source-fragment preparation/analysis adapters. It is not installed because its reviewed GPL-3.0 distribution and mononuclear public generation interface do not justify silently introducing it into the generic plugin.
- NaviCatGA could be layered above a validated component assembler later; it is not a geometrical optimizer.
- Architector is not presented as a Cu/Sn dinuclear builder.
- CREST/xTB is not used to rank or optimize a transition-metal coordination structure without separate validation for the actual elements, oxidation states, coordination chemistry and restraints.

## 3. Exact implementation added

| File | Change |
|---|---|
| pipeline_contracts/model_plugins/structure/fragment_search.py | Adds source-backed STK fragment assembly, bounded donor-axis rigid-body placement seeds, and ASE constrained MinimaHopping with injected calculator. |
| pipeline_contracts/model_plugins/structure/__init__.py | Exports the three new optional entry points. No lifecycle or CLI dispatch is added. |
| pipeline_contracts/model_plugins/structure/requirements-fragment-search.txt | Pins STK and ASE independently from general structure plugin requirements. |
| tests/model_plugins/structure/test_fragment_search.py | Real STK source-file construction/provenance and placement test; negative evidence/hash gate; real ASE EMT/Pt-Cu2 constrained minima-hopping toy test. |
| .github/workflows/fragment-search-acceptance.yml | Hosted Python 3.11 acceptance; verifies exact STK/ASE wheel hashes, tests, compilation and uploads synthetic outputs. |
| pipeline_contracts/model_plugins/structure/README.md | Documents recipe contract, limits, examples and review-only boundary. |

### Input contract

At least two fragment records are required. Each has:

- fragment_id, role (metal or ligand), explicit site_position_angstrom;
- local source path and exact sha256;
- source EvidenceRef (evidence_id, URI, same SHA-256);
- atom_ids, exactly one caller ID for each source atom in source-file order;
- metal_anchor_atom_id, or ligand donor_atom_ids (one or two);
- one coordination_edges record per ligand donor with both fragment IDs, both atom IDs and explicit distance interval;
- explicit internal_bond_distance_tolerance_angstrom and random seed.

The initial reader intentionally restricts direct STK file input to MDL V3000 .mol/.sdf. It does not guess bonds from XYZ or claim CIF support. A separately audited conversion must provide original and converted checksums plus a complete source-to-converted atom map before other formats can be admitted.

### Topology and provenance behavior

STK receives the actual fragment BuildingBlocks, mapped metal-anchor/donor functional groups, custom metal/ligand vertex prototypes, and exact declared topology edges. It is not asked to infer a metal node or donor. For a symmetric/linear bidentate input whose source core centroid lies on its donor axis, a deterministic perpendicular fallback is applied through the STK vertex placement API to avoid zero-vector alignment; otherwise STK's default placement is used. Returned AtomInfo is used to make a bijective source-to-output atom map. Source internal graph edges and orders are compared to the constructed graph. Undeclared inter-fragment edges, missing/duplicate source atoms, missing donor mappings, wrong checksums and absent EvidenceRefs fail closed. Assembled XYZ and topology sidecar are checksummed and include copied original fragment files.

### Bounded placement behavior

The separate placement stage rotates whole ligand fragments around their explicit donor axes. It does not distort internal geometry or move donor anchor coordinates. Every generated seed retains the transform list, recipe/source hashes and output SHA. Neighbor-list overlaps below the caller's distance threshold are rejected and counted. This stage is a placement ensemble only; it does not calculate energy.

### Constrained global search behavior

The optimizer stage requires a caller-supplied ASE Calculator and a matching canonical parameter fingerprint. It uses ASE MinimaHopping, which performs repeated molecular-dynamics hops followed by local minimization; QuasiNewton remains the documented default local minimizer. Hookean upper-distance restraints are attached for all declared internal and coordination edges. Optional fixed atom IDs and plane restraints are separate explicit inputs. The lower and upper declared distance bounds and nonbonded-overlap threshold are checked after each minimum; a restraint violation is preserved as a rejected diagnostic rather than silently treated as success.

Each run records raw hop log, minima trajectory, per-minimum extxyz, energy, maximum force, convergence, fixed-atom preservation, bond distances, topology fingerprint, aligned RMSD cluster, calculator name/version/parameters/hash, random seed, exact input SHA and output checksums. ASE trajectory files may omit arbitrary custom arrays; before identity-mapped analysis the adapter verifies atom count, element order, cell and PBC, then restores source arrays by ASE's unchanged atom-index order and records whether this rebinding was required. RMSD comparison uses the same fixed atom identity order and topology fingerprint; it is not advertised as exact graph-isomorphism or exhaustive non-isomorphic enumeration.

## 4. Hosted acceptance design and current status

The dedicated workflow pins:
- STK 2026.10.25.0, MIT, wheel SHA-256 a7eb6c42debb72d21e3889dc8a8a759e6ff76c6b47ff67d9504e1fa2b8ab1201;
- ASE 3.30.0, LGPL-2.1-or-later, wheel SHA-256 09b3d209e8da4304af1102e1b9a5a62a12fb973e6a4cc2f5b4dec553e37301b2.

Acceptance tests are designed to establish:
1. Real STK parsing of at least two MOL source fragments, mixed Cu/Sn metal vertices, bidentate ligand donor mappings, complete AtomInfo lineage, all declared edges/internal bonds, checksums and extxyz sidecar read-back.
2. Negative cases for missing EvidenceRef and incorrect source SHA before output creation.
3. Real ASE MinimaHopping on a small synthetic Cu2/Pt(110) toy system using EMT, a Cu-Cu Hookean restraint, fixed Pt atoms and explicit plane restraint. The test requires multiple distinct minima while checking that the declared Cu-Cu distance and fixed substrate remain intact.

**Hosted acceptance verified on current PR head `9c6feeeebbe5aa6d76869263418ddc6de2bef789`:** [dedicated PR Actions run](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46380958144) and [push Actions run](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46380947048) both completed successfully. The test now explicitly requires at least two topology-valid minima in distinct RMSD clusters. Both pinned upstream wheels passed SHA-256 checks; all three real-library acceptance tests passed; compileall passed; and the synthetic artifact bundle was uploaded as artifact `15357609647`.

Observed synthetic artifact facts:
- STK assembly: 29 atoms, formula `C5H18CuN4Sn`; all 4 explicitly declared coordination edges and all 25 internal bonds passed their declared distance intervals; extxyz round-trip maximum coordinate delta was (4.99\times10^{-9}) Å.
- Rigid-body placement: 3 seeds retained, 0 overlap rejections and 0 duplicate placements.
- ASE search: 3 minima and 3 identity-mapped RMSD clusters. Two minima passed topology/fixed-atom/convergence/overlap gates and remain `UNAPPROVED_REVIEW_ONLY`; one minimum violated the declared Cu-Cu upper distance and was retained as `RETAINED_REJECTED_DIAGNOSTIC`, not promoted. Source atom arrays were restored only after atom count, element order, cell and PBC matched the original input.
- The synthetic structure and EMT calculator are API/algorithm fixtures only. They are not CORR chemistry, not a Cu/Sn energy model, and not scientific approval.

**Broader repository contract workflow verified on current PR head:** [contract-test Actions run](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46380958194) completed successfully. Its final full-suite summary was **431 passed, 5 skipped, 7 warnings, 140 subtests passed**; the Scientific Planning E2E step reported **39 passed, 1 warning, 14 subtests passed**. The test-contract step reported **6 passed, 11 subtests passed**. The current PR head is the exact head on which the dedicated acceptance and full repository contract workflows completed successfully.

## 5. Remaining scientific input before any real CORR assembly

Current evidence does not provide a complete, source-backed fragment recipe. Before a real target can even be assembled, the input package must bind, without inference:

1. The exact source CIF/MOL2/MOL/SDF/XYZ file for every metal-containing substructure, ligand, support, solvent and axial/bridging fragment, with URI, locator, file SHA and a source-to-converted atom map for each conversion.
2. Source atom IDs, elemental identities, formal charges, connectivity, bond orders, protonation/tautomer state and explicit fragment membership. A formula alone does not provide these.
3. Every metal node identity, oxidation state/formal charge, spin/multiplicity assumption, coordination environment and explicit metal anchor atom.
4. Every ligand donor atom identity and exact donor-to-metal coordination edge list, including whether each ligand bridges one or multiple metal centers.
5. Source-backed target site coordinates or an approved geometric placement specification: relative metal positions, ligand site positions, coordination distance/angle intervals, axial/bridging site identity, and allowed rigid-body/torsional degrees of freedom.
6. Explicit treatment of every required axial water/solvent/support fragment and its atom/donor IDs. A missing axial ligand is not silently dropped.
7. An explicitly selected calculator/engine and versioned parameters suitable for the exact Cu/Sn element set, charge/spin state and intended environment, plus independent evidence that the calculator's energy ranking and gradients are applicable. The EMT toy test does not satisfy this requirement.
8. Owner-approved chemical decisions and downstream independent topology/geometry/scientific review needed before any candidate could be approved or frozen.

Pipeline can now represent and test a fragment-first assembly/search route. It cannot determine missing chemical identities, oxidation states, ligand protonation, donor mappings, CORR coordinates or a physically valid Cu/Sn calculator from a full formula or negative COD search.

## 6. Boundaries

- No exact-composition COD search was restarted as the production strategy.
- No files on PR #37/#72/#77/#78 or any other open PR branch were changed.
- No main update, branch merge, ProjectPipeline lifecycle integration, production Artifact registration, user approval, CORR geometry, CP2K/DFT, HPC or Slurm run occurred.
- This PR must remain Draft/open/unmerged pending code review and hosted acceptance.
