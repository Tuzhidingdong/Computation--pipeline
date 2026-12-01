# FINITE_CLUSTER operation descriptor 1.0.1

## Identity and discovery

- Descriptor ID: `pipeline.structure.finite_cluster_construction`
- Descriptor version: `1.0.1`
- Descriptor schema: `1.1.0`
- Stable capability ID: `structure.finite_cluster.ase_builder`
- Capability version: `1.0.0`
- Operation: `build_finite_metal_cluster` / `construct_cluster`
- Provider: `ase_finite_metal_cluster`
- Model family: `FINITE_CLUSTER`

The descriptor is registered in the existing structure operation registry and
is discoverable through
`structure_operation_descriptors("FINITE_CLUSTER")`. It declares the
`geometry_candidate_set` input and typed `candidate_structure` output used
by the ModelRecipe 1.1 DAG. The capability and operation versions remain
1.0.0; descriptor 1.0.1 adds the versioned operation-policy metadata and
registry contract without silently changing the Builder API.

Descriptor 1.0.0 remains checked in and loadable by exact version, preserving
previously pinned Recipe replay identities. New planning selects the latest
registered descriptor by semantic version.

## Vacuum default and meaning

The named default is:

- Parameter: `vacuum_padding_per_side_angstrom`
- Value: `15.0`
- Unit: Å
- Provenance class: `OPERATION_DEFAULT`
- Default ID: `finite_cluster.vacuum_padding_per_side_angstrom`

ASE `Atoms.center(vacuum=value)` applies the specified vacuum padding on
both sides of each Cartesian axis. Thus 15.0 Å means 15.0 Å beyond the minimum
and maximum atomic coordinate on each axis; each resulting cell length is the
atomic coordinate extent plus 30.0 Å. It is not a total vacuum width or a
target cell dimension.

The canonical Recipe parameter maps, via the pinned descriptor contract, to
the existing Builder keyword `vacuum_angstrom`. The Builder passes that
value to ASE's `Atoms.center(vacuum=value)`.

## Precedence and provenance

1. A unique source-backed Manifest value wins.
2. When multiple source-backed values conflict, a matching
   `APPROVED_BY_USER` DecisionRecord must identify the exact parameter subject
   and selected value.
3. Only when neither exists does this descriptor inject 15.0 Å as
   `OPERATION_DEFAULT`.

The materializer rejects missing, multiple, unsupported, or hash-mismatched
explicit provenance. Default provenance records the descriptor ID, version,
canonical SHA-256, default ID and value SHA-256. Recipe validation re-resolves
the exact descriptor version and checks the pin, value hash and provenance.
Changing the descriptor version therefore changes the replay identity.

The legacy parameter `vacuum_angstrom` remains readable and is normalized to
`vacuum_padding_per_side_angstrom`. Conflicting old and canonical aliases are
rejected.

## Scope boundaries

This descriptor applies only to generic unary isolated finite-cluster
construction. It does not set or modify:

- periodic bulk/supercell cell dimensions;
- surface/slab vacuum thickness;
- CP2K `CELL` dimensions;
- CP2K `POISSON/PERIODIC` or `POISSON_SOLVER` configuration, including MT;
- electrostatic-boundary convergence, scientific approval, or model freeze.

The 15.0 Å value is versioned operational policy metadata, not a scientific
constant, Manifest Evidence, CORR-specific setting, or user approval. A
different policy requires a new descriptor version. The previous descriptor
remains available for pinned Recipes.

The Builder still creates only an isolated geometry candidate. It does not
infer alloy ordering, choose an unresolved geometry or lattice, create
support fragments, assemble a complete supported catalyst, relax structures,
or execute a calculator/DFT/HPC workflow. Candidate construction remains
plan-only until the required candidate selection and independent
build/read-back validation path are established.
