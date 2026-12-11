# Electronic properties handoff v1.0.0 — cross-repository contract

## Locked provider revision

The Pipeline adapter is pinned to the merged `Tuzhidingdong/Data_analysis` main
revision that contains the CDD/d-band/Bader and Fukui/GTH Molden operations.

| Lock | Value |
|---|---|
| Repository | `Tuzhidingdong/Data_analysis` |
| Commit | `805a9cb657d6ad222c1ada6926179aafc5f4987e` |
| Git tree | `b7d64918336af77bf298b477828a5308d8f91ead` |
| Pipeline constants | `EXPECTED_DATA_ANALYSIS_COMMIT`, `EXPECTED_DATA_ANALYSIS_TREE` |
| Constant location | `pipeline_contracts/integrations/data_analysis.py` |

Both commit and tree are checked. Update them together when deliberately advancing
the provider pin; do not weaken the exact-commit / exact-tree verification.

## Operation input mapping

The Pipeline manifest is produced and validated by
`pipeline_contracts.cp2k_electronic_workflows` and the frozen schema
`pipeline_contracts/schemas/electronic_properties_handoff.v1.0.0.schema.json`.
Data_analysis owns Artifact registration and execution. File paths in the handoff
must therefore be resolved to registered Artifact IDs before invoking operations
that consume Artifact IDs.

| Data_analysis operation | Handoff fields and registration mapping |
|---|---|
| `dft.cube.cdd` | Register `cdd_fragments.complex_ab`, `fragment_a`, and `fragment_b` as Gaussian Cube Artifacts. Their registration provenance must explicitly declare `field_quantity=electron_density` and a supported `field_unit`. Pass the resulting three IDs as `artifact_ids` in that exact order. Preserve each fragment's atom indices, charge, multiplicity and source SHA lineage. |
| `dft.pdos.d_band_center` | Register each `artifacts.pdos[]` path as `cp2k_pdos`; pass one or more IDs as `artifact_ids`. Preserve `scope`, `group_label`, `atom_indices_1based` and `spin` in Artifact provenance. Data_analysis independently requires verified ground-state task-family and Fermi-reference evidence; those parser/evidence fields are not supplied by this handoff schema. |
| `dft.charge.bader` | Register `artifacts.cubes.e_density` as a Gaussian Cube and pass its ID plus top-level `expected_valence_electrons`. The handoff fixes `field_quantity=electron_density` and `bader_eligible=true`. Artifact registration must additionally provide an explicit density `field_unit`, which is required by Data_analysis but is intentionally not added to the frozen v1.0.0 schema. |
| `dft.fukui.analysis` | Register the Cube path in each `fukui_states` entry as a Gaussian Cube with explicit `field_quantity=electron_density` and `field_unit` provenance. Pass the N/N-1/N+1 state mapping with the corresponding Artifact ID, charge and multiplicity. Data_analysis requires the neutral state plus at least one charged state and enforces registered electron-density Cube/grid checks. |
| `dft.multiwfn.bond_order` | Pass `artifacts.molden` as the `molden` mapping after registering/verifying the source. Its `path`, `sha256`, `pseudopotential_family=GTH` and `effective_core_charges` are the GTH/MO audit inputs. Pass the expected valence-electron count and molecular charge for the occupied-MO check. |

The tests in `tests/test_electronic_handoff_integration.py` exercise this
projection with synthetic paths, checksums and Artifact IDs only. They do not
invoke CP2K, Multiwfn, a live Data_analysis checkout, or any scientific system.

## Publication plotting operation contract

The pinned Data_analysis release also exposes the four deterministic publication
plot operations:

- `dft.plot.reaction_pathway`
- `dft.plot.group_comparison`
- `dft.plot.pdos_dband`
- `dft.plot.cdd_planar`

Each operation returns a 300-DPI PNG, a vector PDF, its source-data CSV, and a
`visual_qa_report.v1.0.0` report. The report envelope carries
`schema`, `schema_version`, `passed`, `status`, `strict`, `thresholds`,
`summary` and `checks`. Threshold metadata includes minimum DPI, minimum
font size, canvas tolerance and text-overlap limits. Summary metadata records
pass/warning/failure counts, collision/clipping counts and failure IDs. Each
check carries an ID, status and explanatory message. Warnings remain distinct
from hard failures; consumers must inspect the report's aggregate status and
failure/collision/clipping fields rather than treating every warning as a failed
figure.

The lightweight assertions in `tests/test_electronic_handoff_integration.py`
pin these four operation IDs and the report envelope alongside the electronic
handoff mapping. The assertions use contract fixtures only; they do not claim a
live 10-state WP3 calculation.

## Validation boundaries

- CDD, PDOS, Bader and Fukui file inputs must be registered by Data_analysis;
  the handoff's file paths are not themselves Artifact IDs.
- CDD/Fukui Cube density semantics and units, Bader density-unit provenance,
  and PDOS task-family/Fermi evidence are additional upstream registration/parser
  requirements, not silently inferred from the handoff.
- Molden SHA and the GTH element-to-q map remain explicit and are passed to the
  Data_analysis preflight.
- No project, molecule, job, cluster, account or local absolute path is embedded
  in production code or this contract.
