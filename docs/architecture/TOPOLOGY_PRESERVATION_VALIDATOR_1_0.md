# Topology Preservation Validator 1.0

## Scope

`validate_topology_preservation_report` independently checks the result of
`pre_relax_and_filter_candidates`. The validator reopens the exact source
candidate-set and explicit topology files using runtime-recorded paths and
SHA-256 receipts. It does not trust provider-supplied `topology_preserved`,
`force_gate_passed`, or candidate-selection summaries.

## Independent checks

- Reopens the typed JSON output and verifies the output SHA, adapter and
  operation identity.
- Reopens the source candidate set and topology graph and matches both files
  to the source SHA values captured by the DAG runtime.
- Requires atom identity, element order, fragment identity, role, cell and PBC
  to be preserved.
- Recomputes every explicit baseline-bond distance against either the declared
  distance interval or the declared stretch/tolerance rule.
- Recomputes unexpected new-bond and possible mobile-proton transfer flags
  using the explicitly supplied element-pair cutoff table. It never infers a
  bond graph.
- Re-evaluates the fmax receipt gate when relaxation was requested; a missing,
  non-finite, above-threshold or unconverged force receipt cannot pass.
- Replays the deterministic coordination-fingerprint/aligned-RMSD diversity
  selector from source candidate order and compares the exact selected and
  nonselected candidate IDs. Energy values are not used by the replay.
- Checks that selected, nonselected and rejected records partition the original
  candidate inventory, preserve the provider's diagnostic report and remain
  explicitly unapproved.
- Confirms the runtime-claimed calculator identity agrees with the output
  record. This is an identity receipt only, not proof of model weights.

## Explicit non-goals

This validator does not independently calculate MLIP energy or forces, verify
MACE model weights, establish model-domain applicability, infer chemical
connectivity, certify adsorption chemistry, or grant scientific approval.
A passed topology report means only that the declared topology/distance and
technical convergence gates were satisfied.

The dedicated Linux/Windows acceptance suite now verifies this output
validator contract. The operation descriptor deliberately remains
`integration_status=NOT_REGISTERED`. Provider integration, source evidence,
license, applicability, dependency and approval gates remain separate
prerequisites for any executable DAG stage; validator verification alone does
not make the operation executable.
