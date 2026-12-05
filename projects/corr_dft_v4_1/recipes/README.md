# corr_dft_v4_1 data recipes

These files contain the v4.1 chemistry/project choices only. No v4.1 symbols,
formulas, atom counts, or potential labels are embedded in `pipeline_contracts/`
or `skills/`.

## Authority and limits

- `owner_supplied_requirements.txt` is the provenance source for owner-provided
  system identities and workflow constraints. It is not literature evidence.
- WP1 records explicit STK BuildingBlock SMILES, per-atom identities, formal
  charges, donor indices, coordination edges, and initial vertex anchors.
  Coordinates are initial geometry hypotheses, not experimentally sourced or
  optimized structures.
- The atom inventories are 70 atoms for Cu-20 and 71 atoms for SnCu-20.
- The valence-electron map in the owner request gives 274 e- for Cu-20 and
  283 e- for SnCu-20. It cannot simultaneously produce 417/426 e- or the
  originally requested multiplicity sets. The recipe stores the corrected
  parity-compatible multiplicities and preserves the rejected owner values
  as an explicit reconciliation record.
- The requested Sn-q14 label is locked. A custom potential file is required;
  it is not silently replaced with the CP2K library Sn-q4 entry.
- WP2 requires exactly three `fragment_id` slices, unchanged Cartesian
  coordinates, non-periodic cells, and one identical MGRID contract.
- WP3/WP4 include the HCCO template, top/edge stratification, two distinct
  hydrogenation targets, and gas-phase H2/H2CCO build data.

These recipes are declarative inputs. They do not claim candidate approval,
geometry convergence, adsorption-energy convergence, or a ready-to-submit
SnCu-20 CP2K input in the absence of the required Sn-q14 potential asset.
