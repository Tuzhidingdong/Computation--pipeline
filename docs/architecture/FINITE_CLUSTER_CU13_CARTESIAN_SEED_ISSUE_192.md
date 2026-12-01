# Cu13 source-backed Cartesian icosahedral seed (Issue #192)

## Executable scope

The registered Builder route is intentionally limited to one input family:

- model family: **FINITE_CLUSTER**
- composition: exactly **Cu13**
- geometry: one explicitly evidenced **icosahedron**
- selected ASE count candidate: **ase.cluster.Icosahedron(number_of_shells=2)**
- seed state: **IDEALIZED_UNRELAXED_NOT_APPROVED**
- file: non-periodic **extxyz** containing Cartesian coordinates

The ASE Icosahedron candidate is used only to identify the 13-atom two-shell topology/count. Its count-probe scale is explicitly marked non-physical and is never used for coordinates. This route does not require or infer a bulk FCC lattice constant.

## Source-backed length contract

The file finite-cluster-cartesian-seed-parameters.schema.json is the typed parameter contract. It requires:

| Parameter | Accepted value | Meaning |
|---|---:|---|
| center_shell_distance_angstrom | 2.322 Å | center Cu to each of twelve shell Cu atoms |
| shell_nearest_neighbor_distance_angstrom | 2.441 Å | nearest-neighbor edge length on the twelve-vertex shell |
| distance_tolerance_angstrom | 0 < tolerance ≤ 0.001 Å | explicit acceptance tolerance |
| vacuum_padding_per_side_angstrom | explicit finite value ≥ 0 Å | file cell padding only; not a physical cluster dimension |

Both distance values require complete EvidenceRefs with source type, URI, byte SHA-256, and a page/table/figure locator. Those refs must also appear unchanged in the invocation's full source_evidence_refs collection. The Builder does not hardcode a source digest: callers must supply the SHA-256 of the exact source bytes held by their Artifact custody workflow.

The geometry is an idealized regular icosahedron generated from the cited center-to-vertex distance using the golden-ratio vertex construction. Its twelve shell edges are approximately 2.4415 Å, within the explicit 0.001 Å tolerance of the reported 2.441 Å mean. These coordinates are a derived unrelaxed seed, not the original paper's optimized Cartesian coordinates and not a CORR DFT result.

Public reference: Alvaro Posada Borbón, The structure of metal-oxide interfaces investigated by genetic algorithms, Chalmers University of Technology (2016), §3.3.1, Table 3.7 and Figure 3.13, printed p. 27. The table reports Cu13 icosahedral GA-GM mean distances of 2.322 Å (center-to-shell) and 2.441 Å (shell external nearest neighbors):
https://publications.lib.chalmers.se/records/fulltext/239149/239149.pdf

## Invocation contract

The existing build_finite_metal_cluster operation accepts the following additional source-backed form:

- model_family: exact FINITE_CLUSTER
- geometry_candidate_set: schema/fingerprint-valid candidate set with source-backed Cu13 formula and icosahedron shape claims
- selected_candidate_id: one exact candidate from that set
- project_run_binding: Project Run ID plus Manifest, Inventory and Selection IDs/SHA-256 values; all three records must refer to the same Run and target, and Selection must name the selected candidate
- construction_parameters: the typed parameter object above
- source_evidence_refs: immutable formula, shape and both distance EvidenceRefs

Missing/ambiguous bindings, hashes, source locators, distance values, or candidate selection are a NEEDS_DECISION result before an output file is created. Existing legacy direct calls without the typed source-backed form remain unchanged, but the Registry does not declare those general routes executable.

## Independent validation

validate_finite_cluster_build_readback is dispatched through the existing ModelPluginRegistry. It reopens the output file from disk and recomputes its raw SHA-256. It does not treat Builder-supplied validation flags as evidence.

A PASS requires all of the following:

1. Raw output SHA and byte count match the Builder output record; ASE 3.30.0 independently parses the file as extxyz.
2. Exactly 13 atoms are present, every atom is Cu, all coordinates are finite, and PBC is false on all axes.
3. The center/shell atom IDs and deterministic coordinate ordering survive serialization; coordinates match the declared Cartesian seed.
4. All twelve center-shell distances and the thirty shell nearest-neighbor edges match the typed source-backed distance contract within tolerance; each shell vertex has degree five.
5. The cell is consistent with the explicit per-side padding.
6. Embedded candidate ID, candidate-set SHA, Project Run, Manifest, Inventory, Selection, complete EvidenceRefs and construction parameters match the validator invocation exactly.

The persisted StructureValidationReport/1.0.0 includes the selected candidate, run binding, source refs, input hashes, output hash and independent check results. Builder output remains PENDING_INDEPENDENT_VALIDATOR until this separate operation returns PASS.

## Scientific boundary

The output is an idealized, unrelaxed, unapproved initial geometry only. This route does not perform optimization, energy evaluation, DFT, CP2K, HPC/Slurm, oxidation-state inference, charge/spin inference, alloy ordering, support assembly, approval, or freeze. No claims are made for Cu clusters other than Cu13 or for any other element or geometry.
