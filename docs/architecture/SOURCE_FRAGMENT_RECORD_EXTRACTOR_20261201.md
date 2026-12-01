# Source Artifact to FragmentRecord extractor v1.0.0

## Purpose and boundaries

This module converts a custody-verified source Artifact into the already-published fragment_record/1.0.0 contract. It is a parser and explicit selector, not a fragment-discovery engine, chemistry-inference engine, geometry generator, scientific approver, or second Artifact registry.

Production inputs must be VerifiedSourceArtifact instances returned by the #104 Data_analysis custody adapter:
pipeline_contracts.scientific_planning.structure_sources.artifact_custody.read_verified_source_artifact.

That adapter resolves only by registered Artifact ID, reads through Data_analysis open_artifact, independently checks byte SHA-256 and size, and exposes the API-resolved path. The extractor repeats byte, record-identity, size, and resolved-path checks. It does not accept an arbitrary caller-supplied path as Artifact identity.

## Public API

The public function is:

    extract_fragment_records(
        verified_sources,
        extraction_requests,
        *,
        component_plan,
        approved_decision_records=(),
        limits=None,
    ) -> FragmentExtractionResult

Each request explicitly names one Artifact ID, stable fragment ID, role (metal or ligand), EvidenceRef ID, and exactly one selection form:

- source_atom_ids: exact source atom labels/IDs; output order is restored to source row or file order.
- selection_rule={"kind": "all_atoms"}.
- CIF only: selection_rule={"kind": "label_prefix", "value": "..."}.

No free-form prompt, expression, formula, proximity rule, SMARTS, or executable extraction instruction is accepted. The selector does not infer which atoms are a ligand or metal cluster.

Donor atom IDs require explicit donor_provenance. A metal fragment requires an explicit metal_anchor_atom_id and metal_anchor_provenance. Provenance must resolve to EvidenceRefs in the supplied ComponentPlan or to APPROVED_BY_USER DecisionRecords also referenced by that plan. A pending or unapproved decision is not accepted.

Results have status EXTRACTED, PARTIAL, or BLOCKED. The result includes typed issue codes and a canonical records SHA-256.

## Supported source formats

| Format | Parser | Source-of-truth behavior | License |
|---|---|---|---|
| CIF | Existing structure_sources.cod._parse_cif backed by ASE | Reuses the existing parser's retained original _atom_site loop rows, labels, coordinates, occupancy, source fields, cell, PBC and symmetry metadata. Reads bonds only from explicit _geom_bond label rows. | ASE: LGPL-2.1-or-later |
| MOL / SDF | RDKit Chem.MolFromMolBlock with sanitization disabled and source hydrogens retained | Preserves connection-table atom order, bond endpoints, bond order, formal charges and source conformer coordinates. A single MOL/SDF record is supported per Artifact. | RDKit: BSD-3-Clause |

ASE is required for CIF and RDKit is optional for MOL/SDF. If the dependency is absent, the extractor returns DEPENDENCY_UNAVAILABLE. It does not fall back to distance-derived connectivity, guessed geometry, or a second parser. Unknown formats return UNSUPPORTED_FORMAT.

Runtime parser versions are recorded in every FragmentRecord.

## Atom, graph and geometry lineage

- The record binds source Artifact ID, original source-byte SHA-256, byte size, source URI, format, parser ID/version/license, extraction policy version, EvidenceRef and the exact source selection.
- CIF atom identity is the original _atom_site_label. Missing or duplicate labels block extraction. Original row indices, type symbols, fractional or Cartesian coordinates, coordinate units, occupancy, disorder group and original source fields are retained.
- CIF cell matrix, PBC, cell parameters, space-group metadata and disorder status are retained as source geometry metadata.
- CIF connectivity is taken only from explicit _geom_bond atom-site label rows and source bond-type values. Non-identity symmetry-coded bonds are rejected because they cannot be represented as a simple intrafragment edge for the selected source cell.
- If a CIF has no explicit bond loop, atom and coordinate records can be retained, but connectivity_status is UNRESOLVED and FRAGMENT_GRAPH_UNRESOLVED is reported. No distance-based covalent bond inference is performed.
- MOL/SDF source IDs are stable source-order IDs (sdf_atom_0001, etc.). Source atom and bond order is retained. No protonation, oxidation-state, spin, or donor inference is performed.
- Source coordinates are carried as source geometry only. The extractor creates no new coordinates.
- A deterministic source_atom_id-to-fragment_atom_id map and fragment_graph_sha256 are retained. Stable IDs and canonical JSON make repeated extraction deterministic.
- CIF formal charge is left unknown. MOL/SDF formal charge is recorded only when represented in the source connection table. Donors and metal anchors are recorded only from explicit requests and cited provenance.

CIF disorder groups are preserved. A selection containing multiple alternate sites from the same non-empty disorder group is blocked as AMBIGUOUS_ALTERNATE_SITE. The extractor does not collapse alternate atom-site rows.

## Bounded behavior

Defaults are 128 MiB per source, 5,000 atoms per fragment, 20,000 bonds per fragment and 100 extraction requests. Hard upper bounds are enforced.

Wrong source SHA, record identity or byte size; a tampered API-resolved path; unsupported format; missing optional dependency; malformed/truncated source; duplicate or missing atom labels; invalid selection; unknown EvidenceRefs; missing donor/anchor provenance; and ambiguous alternate sites fail closed with explicit issue codes.

## Schema and downstream conformance

The extractor emits the existing schema without redefining it:

- Schema version: fragment_record/1.0.0
- Schema path: docs/architecture/schemas/fragment-record.schema.json
- Pinned Git blob SHA-1: cd60ea6808ea6d671a947076f885cd338ea7bde6
- Downstream consumer: pipeline_contracts.scientific_planning.structure_candidates.generate_structure_candidates

The candidate engine remains responsible for validating the exact ComponentPlan, source Artifact refs, source SHA, EvidenceRefs, explicit CandidateSpace, and graph/donor constraints. The extractor does not generate CandidateSpace, select a scientific topology, approve decisions, register derived artifacts, or promote any operation to production-ready.

## Test fixtures and dependency notices

The source-backed SDF fixture tests/fixtures/source-backed/1XP0_ligand.sdf is copied byte-for-byte from RDKit upstream commit b7bd112ceaa1c6b3dcbf001f42751dca7c47f5e9, upstream Git blob 0673de52d93f4a5bd5d4df9132d9c78fcf8ae29a, and is 4,703 bytes. Its source connection table declares 34 atoms and 37 bonds. It is redistributed under RDKit BSD-3-Clause terms; the full upstream license text is retained beside it. Its test-only nitrogen donor allowance is documented as a harness input and is not a scientific donor assignment.

Unit tests use a clearly labeled SYNTHETIC_TEST VerifiedSourceArtifact wrapper to isolate parser behavior while using the actual source fixture bytes. They do not claim that a synthetic wrapper is real Data_analysis custody acceptance. The separate real Data_analysis API integration acceptance remains owned by Issue #104 and requires its pinned Data_analysis environment.

The extractor does not call Builder, geometry search, calculators, energy ranking, Review/Approval/Freeze, DFT, HPC, or Slurm.


## Redacted machine-readable FragmentRecord example

The following is a schema-shaped illustrative record. Artifact ID, path, URI and digest are deliberately redacted placeholders and are not resolvable source evidence.

```json
{
  "schema_version": "fragment_record/1.0.0",
  "fragment_id": "redacted-metal-fragment",
  "role": "metal",
  "source": {
    "artifact_id": "ARTIFACT-REDACTED",
    "path": "/redacted/data-analysis/artifacts/ARTIFACT-REDACTED",
    "uri": "redacted://source-record",
    "sha256": "0000000000000000000000000000000000000000000000000000000000000000"
  },
  "evidence_ref": {
    "evidence_id": "EVIDENCE-REDACTED"
  },
  "parser": {
    "name": "redacted-source-parser",
    "version": "0.0.0"
  },
  "extraction": {
    "method": "explicit-source-atom-selection",
    "version": "source-fragment-extraction/1.0.0"
  },
  "atoms": [
    {
      "source_atom_id": "Cu1",
      "element": "Cu"
    }
  ],
  "atom_ids": [
    "Cu1"
  ],
  "connectivity_status": "EXPLICIT",
  "bonds": [],
  "donor_atom_ids": [],
  "metal_anchor_atom_id": "Cu1"
}
```

This example demonstrates shape only. It must never be used as a real ComponentPlan input, Artifact record or chemistry decision.

The extractor also requires the custody adapter's explicit read-back attestation (Artifact ID resolution, Data_analysis open_artifact, record identity, SHA-256 and byte-size verification) and verifies that the attached DataAnalysisArtifact ObjectRef matches the same Artifact ID, schema version and byte digest. A Python type name alone is not treated as sufficient custody proof.
