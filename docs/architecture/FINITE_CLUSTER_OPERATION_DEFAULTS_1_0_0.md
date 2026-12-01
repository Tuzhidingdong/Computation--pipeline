# FINITE_CLUSTER construction defaults — descriptor 1.0.0

This descriptor applies only to unary isolated finite-metal-cluster construction.

- Descriptor: pipeline.structure.finite_cluster_construction
- Version: 1.0.0
- Operation: build_finite_metal_cluster / construct_cluster
- Default: vacuum_padding_per_side_angstrom = 15.0

The value is a Cartesian padding distance, not a total vacuum width. ASE Atoms.center(vacuum=value) places the specified vacuum on each side of the atomic positions. Therefore 15.0 Å means 15.0 Å on both the negative and positive face of every Cartesian axis; each resulting cell dimension is the atom-position extent plus 30.0 Å. See https://docs.ase-lib.org/ase/atoms.html#ase.Atoms.center.

An explicit, source-backed Manifest parameter wins. When source-backed candidates conflict, only a matching APPROVED_BY_USER DecisionRecord may choose among them. An approved value with no current Manifest competitor is reusable only while its EvidenceRefs still resolve in the current Project Run. Otherwise the registered operation descriptor supplies 15.0 Å.

The fallback is recorded as OPERATION_DEFAULT, not as Manifest Evidence or user confirmation. The construction step stores the descriptor ID, version and canonical SHA-256, plus the default ID, descriptor pin and parameter-value SHA-256. Explicit and approved parameters retain their own source kinds. The previous synthetic QA example with an explicit 5.0 Å value is a test input, not a project policy or evidence for the fallback.

This descriptor is not used for periodic supercell dimensions, slab vacuum, CP2K CELL dimensions, CP2K POISSON/PERIODIC, or POISSON_SOLVER (including MT). CP2K MT adequacy must be assessed separately against the electronic-density extent; this geometric padding is not a convergence proof. The CORR DFT v4.1 project profile and its existing cell/MT settings are unchanged.

ModelRecipe 1.0.0 remains the existing single-step FINITE_CLUSTER recipe. Descriptor references and parameter-source rows are optional additions. The legacy alias vacuum_angstrom remains accepted and is normalized to vacuum_padding_per_side_angstrom. No default is hardcoded in the ASE Builder or runtime adapter: a missing descriptor returns PENDING_DESCRIPTOR / implementation gap. A changed default requires a new descriptor version, and existing recipes continue to resolve their exact pinned version.

This operation only creates an isolated geometry candidate for review. It does not infer topology, order alloys, assemble supports, relax structures, calculate energies, run DFT/HPC, approve or freeze a model.
