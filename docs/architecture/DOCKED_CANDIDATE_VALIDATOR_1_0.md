# Docked Candidate Set Validator 1.0

## Purpose

`validate_docked_candidate_set` is an independent output validator for the
registered `dock_finite_cluster_on_support` JSON result adapter. It reopens the
typed output envelope and the exact SHA-pinned support/cluster input files. It
does not trust the provider's `forbidden_pair_constraints_passed` flag or
reported center separation as proof.

## Independently checked invariants

- Output JSON file bytes match the orchestrator-owned output SHA.
- Output envelope and runtime receipt identify the exact docking operation and
  `json_operation_result.v1` adapter.
- The expected operation parameters are bound by a runtime SHA and agree with
  the provider-reported range, forbidden-pair rules, minimum interfragment
  distance and random seed.
- Both source StructureMappings are reopened from their original paths and
  independently matched to their source input SHA-256 receipts. The declared
  JSON Pointer is resolved only after the complete source bytes are verified.
- Every candidate preserves source species and exact combined atom/fragment/
  role arrays; the support coordinates, cell and PBC are unchanged.
- Every candidate preserves the cluster's complete internal pair-distance
  matrix (rigid-body placement only).
- Center-of-geometry separation is recomputed from coordinates and is within
  the requested interval; the provider's reported value must match.
- Minimum interfragment distance and every explicit forbidden-pair selector
  and lower-distance bound are independently rechecked.
- Candidate IDs/counts are consistent and every output remains explicitly
  unapproved; no energy ranking or chemical-bond inference is accepted.

## Explicit non-goals

This validator does not infer or validate new chemical bonds, establish
adsorption-site chemistry, assess charge/spin, optimize geometry, validate MACE
forces, rank candidates by energy, register production Artifacts, or approve
scientific results. Those require separate exact-scope validators and existing
Review/Approval gates.

## Execution status

The output validator contract can be `VERIFIED` after its dedicated positive,
source-SHA tamper and candidate-geometry tamper tests pass. That does not promote
the docking operation's provider integration, source evidence, license,
composition/geometry/platform applicability or dependencies. The operation
descriptor deliberately remains `integration_status=NOT_REGISTERED`; a
ModelRecipe step using it must remain non-executable until those independent
gates are separately closed.
