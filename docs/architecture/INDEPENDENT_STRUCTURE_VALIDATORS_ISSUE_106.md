# Independent structure validators — Issue #106

## Scope and registration

The validators are additive callables dispatched by the existing
`pipeline_contracts.scientific_planning.plugin_registry.ModelPluginRegistry`.
They do not create a second registry, planner, executor, Artifact store or
approval ledger.

| Callable | Independent evidence |
|---|---|
| `validate_source_structure_provenance` | Reopens each source Artifact by Artifact ID through the public #104 custody adapter, recomputes raw-byte SHA-256 and size, and checks the returned identity/read-back status. |
| `validate_fragment_atom_provenance` | Reopens the source bytes; parses SDF/MOL with RDKit; verifies declared source atom indices/order/elements, exact source connection-table edges where exposed, FragmentRecord graph hash, candidate content hash and one-to-one source→candidate atom mapping. |
| `validate_coordination_topology` | Compares source FragmentRecord internal edges, bond-order/provenance records and donor identities with the candidate; independently reopens Builder structure and topology sidecar; compares source atom maps and explicit metal–donor edges. |
| `validate_candidate_geometry` | Reopens Builder structure with ASE, recomputes its byte hash, checks stable atom IDs/order, element inventory, finite Cartesian coordinates, explicit Angstrom/cell/PBC contract, and only the supplied versioned minimum-separation policy. |
| `validate_geometry_report_lineage` | Reopens a geometry report, recomputes its byte and canonical-content hashes, and binds candidate, Builder request, source Artifact IDs, input/output hashes and policy digest to the caller's immutable output record. |
| `validate_topology_report_lineage` | Performs the same independent report and receipt-lineage checks for topology reports. |

`validate_candidate_topology` is a thin ModelRecipe stage alias to the
coordination-topology checker. It is dispatched through the same registry.

## Report contract

Every callable returns `StructureValidationReport/1.0.0`, described by
`schemas/structure-validation-report.schema.json`. The report contains validator/operation identity and deterministic report ID; input/output SHA-256 maps and source Artifact IDs; candidate and Builder-request identity; versioned policy reference and policy SHA-256; parser names/versions; per-check PASS/FAIL records, violations, blockers and warnings; and a canonical SHA-256 over report content.

A report written to an output directory is immutable: an identical retry is
idempotent; a different report cannot overwrite the same validator output path.
The executor can use the returned `status`, `operation_id`, `report_path`,
and `report_file_sha256` to create its immutable step receipt. A validator
failure or missing dependency returns FAIL/BLOCKED; it is not converted to PASS.

## Scientific and integration boundaries

- Source Artifact reads use the #104 public `read_verified_source_artifact` hook. The integration branch at this task's base did not yet contain #104, so real Data_analysis Artifact integration remains blocked until that public adapter is merged. An injected `artifact_reader` exists solely as an explicit test seam; all tests label it synthetic and the validator still checks the returned Artifact ID, raw bytes, SHA-256 and byte size.
- RDKit is used for explicit SDF/MOL connection tables. ASE is used for geometry/coordinate read-back. The generic ASE coordinate parser does not infer bonds from distances. If an explicit source graph is unavailable, a topology request is BLOCKED rather than guessed.
- FragmentRecord source atom index maps are carried in extraction provenance (`source_atom_indices` or `source_atom_index_by_id`), not inferred from coordinate proximity or element order alone.
- The topology checker intentionally allows disconnected components and isolated source atoms. It does not invent connectivity or donor atoms.
- Geometry rules are versioned caller inputs. No universal distance cutoff is installed. Periodic distances use ASE minimum-image handling; explicitly declared internal/coordination bonds can be exempted from the configured non-bonded separation rule.
- Builder self-reported PASS flags are never used as independent evidence. The validator reads the Builder files and sidecars again and recomputes hashes.
- No optimization, calculator/energy ranking, chemistry selection, geometry repair, Approval/Freeze, DFT, HPC or Slurm work is performed.

## Promotion gate

The five validator IDs already referenced by ModelRecipe operation
descriptors are marked `validator_status=VERIFIED` after focused
validator acceptance tests. This does **not** promote any provider operation:
all affected structure operations remain `PLANNABLE_ONLY` because the provider
dependencies, licenses, element/geometry/platform scope, declared limits and
the #88 DAG executor integration still have independent gates. Energy
validation remains NOT_REGISTERED.

## Reproducibility

The focused workflow pins Python 3.11, ASE 3.30.0, STK 2026.10.25.0
(by its upstream wheel SHA-256), and RDKit 2026.9.3. The RDKit SDF fixture
is copied byte-for-byte from upstream commit
`b7bd112ceaa1c6b3dcbf001f42751dca7c47f5e9`; its upstream BSD 3-Clause
notice accompanies the fixture. The STK Builder integration fixture is
explicitly synthetic and is used only to exercise the existing real-library
Builder output contract, not to represent a target structure or scientific
claim.
