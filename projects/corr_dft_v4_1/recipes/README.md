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
- The isolated support bases contain 70 atoms (Cu-20) and 71 atoms (SnCu-20):
  274 electrons (M = 1 or 3) and 283 electrons (M = 2), respectively.
- The isolated 13-atom cluster is a separate 143-electron state (M = 2, 4 or 6).
- The complete support-plus-cluster models contain 83 and 84 atoms: 417
  electrons (Cu-20, M = 2 or 4) and 426 electrons (SnCu-20, M = 1 or 3).
  `electronic_accounting.layers.support`, `.cluster`, and `.complete_model` are
  the only canonical electronic-state declarations. No unscoped `systems`
  alias is emitted, so isolated-support counts cannot be mistaken for the
  complete model.
- The requested Sn-q14 label is locked. The custom q14 asset remains required;
  it is not silently replaced with a q4 potential.
- CP2K basis lookup explicitly declares BASIS_MOLOPT and BASIS_MOLOPT_UCL,
  while the potential lookup declares GTH_POTENTIALS.
- WP2 requires exactly three `fragment_id` slices, unchanged Cartesian
  coordinates, non-periodic cells, and one identical MGRID contract.
- WP3/WP4 include the HCCO template, top/edge stratification, two distinct
  hydrogenation targets, and gas-phase H2/H2CCO build data. The HCCO template's
  terminal H bond vector is aligned outward from the anchor toward the surface normal, leaving the C-C-O chain tangent to the surface. The Cu13 site
  classifier uses a 2.37 Å coordination cutoff, between the Builder geometry's
  first-neighbour shell (maximum 1.8102 Å) and next shell (minimum 2.9290 Å),
  so the first shell defines coordination without counting second-shell pairs.

These recipes are declarative inputs. They do not claim candidate approval,
geometry convergence, adsorption-energy convergence, or a ready-to-submit
SnCu-20 CP2K input in the absence of the required Sn-q14 potential asset.
