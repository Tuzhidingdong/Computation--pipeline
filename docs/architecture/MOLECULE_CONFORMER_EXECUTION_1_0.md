# Molecule conformer execution adapter 1.0

## Public API

Import execute_molecule_conformer_step from the module
pipeline_contracts.scientific_planning.molecule_conformer_execution.

Call it with the Project/Run/target identifiers, a validated ModelRecipe, a Run work root,
the existing ModelPluginRegistry as capability_registry and operation_registry, a trusted
evidence_resolver, and the existing Issue 258 Artifact registrar.

This is a step-level API. The Issue 288 orchestration seam must call it only after the
Issue 284 NEXT_STEP policy says this construction step is the current prerequisite-ready
frontier. It does not create another Planner, registry, Builder, question loop or Artifact store.

## Exact registered capability

- Model family: MOLECULE
- Plugin: rdkit_conformer 1.0.0
- Capability: structure.molecule.rdkit_etkdg_conformer 1.0.0
- Operation: build_molecule_conformer_from_smiles 1.0.0
- Provider: rdkit_etkdg_v3_ase_extxyz
- Route-level capability_id/version and operation/provider IDs are exposed to ModelRecipe planning; optional step capability_ref and builder_capability_ref pins are checked before dispatch.
- Output: one extxyz conformer candidate
- Builder implementation SHA-256 and parameter-schema SHA-256 are resolved from the registered runtime declaration.

The route is limited to H, B, C, N, O, F, Si, P, S, Cl, Br and I. It is not a
transition-metal coordination Builder.

## Molecular identity contract

A SMILES field is not trusted merely because it appears in a ModelRecipe. It must have
one of two provenance forms:

1. APPROVED_DECISION: an APPROVED_BY_USER DecisionRecord for the exact SMILES subject
   and exact Project/Run/target, approved by a Project Owner or authorized delegate.
2. MANIFEST_EVIDENCE: EvidenceRefs reopened by an injected trusted evidence_resolver.
   The resolver must verify exact source bytes and locator and return one unambiguous SMILES identity.

The resolver callable contract is:

    resolved = evidence_resolver(evidence_ref)

    {
        "status": "VERIFIED",
        "evidence_id": evidence_ref["evidence_id"],
        "source_sha256": evidence_ref["source_sha256"],
        "source_readback_sha256": evidence_ref["source_sha256"],
        "locator": evidence_ref["locator"],
        "identity_type": "SMILES",
        "identity_status": "UNAMBIGUOUS",
        "identity_value": "CCO",
    }

The resolver must actually reopen the source and verify the locator. Echoing the ModelRecipe
value is not source verification. Formula-only input, LLM interpretation, ambiguity,
conflicting sources, or absent confirmation return a clarification/blocker and invoke the
Builder zero times.

The confirmed isomeric SMILES is parsed with RDKit. Its complete composition after explicit
hydrogen addition must exactly match ModelRecipe.composition. A declared formal charge is
checked against the parsed graph. Explicit spin multiplicity/spin labels and opaque topology
records block until a separately registered independent validator is available; they are never
silently ignored. A topology that consists only of a canonical/isomeric SMILES is compared
directly against the confirmed graph. Supported machine-checkable constraint strings are
formula, molecular_formula, charge, formal_charge, atom_count, total_atom_count,
canonical_smiles and isomeric_smiles in key=value form. Other constraints block rather than
being ignored or guessed.

## Seed and optimization

When random_seed is omitted, a positive RDKit-compatible seed is derived from SHA-256 over
Project/Run/target, exact recipe digest, molecular graph digest and source EvidenceRef
identities. The algorithm and seed input digest are recorded; the user is not asked for a seed.

optimize defaults to false. If optimize is true, force_field must be explicitly MMFF94 or UFF.
No optimization method is selected automatically. The output is an idealized, unrelaxed
initial conformer.

## Independent validation and canonical Artifact registration

After the existing Builder returns, the adapter reopens the exact extxyz bytes with ASE and checks:
- exact output SHA-256 and byte size;
- exactly one frame;
- exact atom count and explicit-hydrogen composition;
- finite Cartesian coordinates and cell values;
- non-periodic gas-phase boundary (pbc=false).

The molecular graph identity is pinned by the confirmed isomeric SMILES digest. Extxyz does
not encode an authoritative molecular graph; the adapter does not invent connectivity by
distance-based bond guessing and records connectivity_reconstructed_from_coordinates=false.

Verified bytes then pass through the existing Issue 263 immutable StructureArtifact/report/binding
handoff and the existing Issue 258 register_structure_artifact API. A synthetic registrar is
permitted only in contract tests and is not evidence of live Data_analysis registration.
Without the official registrar, the result is ARTIFACT_REGISTRATION_BLOCKED / NOT_REGISTERED;
no mock success is claimed.

## Run-scoped receipt and resume

The immutable generation receipt is stored under:

    <run_root>/<project>/<run>/<target>/molecule_conformer/<request_sha256>/

Its request digest pins ModelRecipe, capability/operation versions, implementation/schema
digests, source identities, Builder parameters and seed. A resume reopens and validates the
exact output bytes before reuse. Changed requests use a different attempt directory. Stale
or partial attempts are never overwritten or silently rerun.

A separate immutable registration receipt stores the canonical DataAnalysisArtifact ObjectRef
after the official registrar's record/byte read-back.

Successful generation always reports:
- STRUCTURE_BUILT_FOR_REVIEW;
- scientific_state=IDEALIZED_UNRELAXED_NOT_APPROVED;
- scientific_validity_status=NOT_ASSESSED;
- owner_approval_status=NOT_REQUESTED.

This is not a relaxed geometry, scientific approval, Freeze or calculation submission.

## Verification boundary

The focused Linux and native-Windows workflow installs ASE, RDKit and jsonschema and runs
synthetic acceptance tests against the actual registered RDKit operation and existing
Pipeline handoff code. Its synthetic registrar exercises only the registrar contract. The
private pinned Data_analysis API must be available in an authorized live environment before
live registration can be claimed.
