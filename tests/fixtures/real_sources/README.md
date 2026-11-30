# Real-source fixture: PDB 2HB1 ligand model

This fixture is a verbatim source-file snapshot of:

- Upstream file: `carbonsilicon-ai/CarsiDock/data/casf2016/2hb1_ligand.sdf`
- Upstream commit: `502cb8f4b769402be628ad001f727a8b21a56cf9`
- Source URL: https://raw.githubusercontent.com/carbonsilicon-ai/CarsiDock/502cb8f4b769402be628ad001f727a8b21a56cf9/data/casf2016/2hb1_ligand.sdf
- Embedded source metadata: PDB entry `2hb1`, ligand model `2hb1_B_512.1`, chain B, auth residue 800, source ID `pdb-bcif`
- V2000 payload: 14 atoms and 14 bonds

The source file is included so the test can run without network access. The regression computes SHA-256 from the fixture bytes at runtime and binds that digest to both the FragmentRecord Artifact ref and the exact ComponentPlan EvidenceRef. The small test-only parser reads only the V2000 atom and bond tables and preserves file-order atom IDs.

## What this fixture proves

It exercises real source-file custody, file hashing, parser-to-atom lineage, explicit internal connectivity, source Artifact preservation, and candidate output provenance using a public PDB-derived ligand model.

## What this fixture does not claim

The Cu atom/fragment and the selected Cu–O coordination edge in the test are synthetic test inputs, not observations from PDB entry 2HB1. Oxygen atoms are merely listed as possible donor-site inputs for this fixture. The edge option is labelled `SYNTHETIC_TEST_ONLY_UNVALIDATED`, and the resulting candidate remains unapproved, geometry-free, and blocked from the PR #84 Builder. This fixture is not evidence that 2HB1 contains a Cu complex or that atom 7 coordinates a metal.

PDB attribution: RCSB Protein Data Bank entry **2HB1**. The upstream repository snapshot is identified above so the exact distributed file is reproducible. The CarsiDock repository's software license is not asserted here to be the license for the extracted PDB-derived coordinates.
