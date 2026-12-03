# User-supplied StructureInput and StructureArtifact contract 1.0

## Boundary

The Structure plugin API separates three concerns:

- **StructureInput** identifies the exact user file and its Project / Run / target.
- **StructureArtifact** preserves the original bytes as an immutable, SHA-256-pinned Run-scoped artifact.
- Technical validation reparses the preserved bytes and writes a separate derived structure mapping, validation report and exact Run/target binding.

A successful parser/integrity report is not scientific validation. Records keep `scientific_validity_status=NOT_ASSESSED` and `owner_approval_status=NOT_REQUESTED`. No coordinates are sorted, translated, rotated, scaled, optimized or relaxed. Derived ASE mappings never replace the user file.

## Formats

The registered ASE importer is model-neutral and declares XYZ, Extended XYZ, CIF and POSCAR/VASP. An XYZ file whose header declares Extended XYZ metadata is detected as EXTXYZ. Unknown formats fail closed. One StructureInput represents exactly one structure; a multi-frame XYZ is not silently reduced to its first frame.

The technical validator checks nonzero atom count, valid element symbols, finite Cartesian coordinates, finite 3x3 cell values, three PBC flags and linear independence of periodic cell vectors. These are format and data-integrity checks, not a judgment that a geometry is physically reasonable.

## API

```python
from pipeline_contracts.model_plugins.structure import intake_validate_and_bind_structure

result = intake_validate_and_bind_structure(
    {
        "schema_version": "structure_input/1.0.0",
        "source_type": "USER_SUPPLIED",
        "source_path": "inputs/user_structure.extxyz",
        "project_id": "project-123",
        "project_run_id": "run-456",
        "target_id": "target-1",
    },
    custody_root="runs/custody",
)
```

The result contains the artifact, validation report and binding. Staged callers can use `import_user_supplied_structure`, `validate_structure_artifact` and `bind_user_supplied_structure` separately. `imported_by` is an unverified caller label, not an authenticated identity.

## Builder capabilities

`StructurePluginRegistry` reads versioned capability JSON validated against `structure_plugin_capability.schema.json`. Importers declare supported file formats and `MODEL_NEUTRAL` scope without global element/composition limits. Builders declare supported model types, elements, exact compositions, geometry, parameter schema and platforms.

The existing Cartesian seed implementation is separately declared as `cu13_icosahedron_cartesian_seed`, scoped only to its Cu13 icosahedron capability. It is not a generic FINITE_CLUSTER rule. Its existing implementation and regression coverage remain intact.

## Integration boundary

This package provides the StructureArtifact and same-Run/target binding consumed by the USER_SUPPLIED package/execution route (#245). Planner routing is owned by #247. This module does not create calculation tasks, user execution confirmations, CandidateSets, ModelRecipes, Owner DecisionRecords, approvals or freezes.
