# Schema-driven Intake TOML generation

## API

The public renderer is:

\`generate_intake_template(*, schema_pack, project_profile=None, task_context=None) -> str\`

It consumes the validated, versioned Task Schema Pack through read-only structural access. It does not load arbitrary modules, execute pack-supplied code, mutate the pack or replace the Registry's validation. The renderer is a consumer of the SchemaPack/FieldSpec contract; it does not duplicate the Registry or expose a second schema definition.

## Task Schema Pack input

The renderer accepts the immutable public model:

- \`SchemaPack.schema_pack_id\` and \`SchemaPack.schema_pack_version\`;
- \`SchemaPack.fields\`, a sequence of \`FieldSpec\` objects;
- \`FieldSpec.field_path\`, \`type\`, \`description\`, \`unit\`, \`allowed_values\`, \`constraints\`;
- \`scope_dimensions\`, \`applicability\`, \`target_stage\`, \`missing_behavior\`, \`owner_confirmation_required\` and \`evidence_policy\`;
- \`items_type\` for array element guidance and \`object_schema\` for object-schema state/reference;
- \`SchemaPack.object_schemas\`, containing separately versioned \`ObjectSchemaSpec\` definitions and their \`ObjectMemberSpec\` fields.

The function also accepts structurally equivalent mappings or dataclass-like objects, which allows isolated tests and callers to use the same contract without importing or mutating the registry. Exact pack IDs and versions remain authoritative.

## Output layout

The template begins with generic Intake metadata, separate from pack-specific fields:

- \`intake_schema_version\`;
- \`schema_pack_id\`;
- \`schema_pack_version\`;
- optional \`project_id\`;
- optional \`profile_version\`.

The remaining comments and TOML table paths come only from applicable fields in the selected pack. Canonical paths are retained. Table and key names are quoted when TOML requires it. Field and object-member ordering is deterministic.

Placeholders are comments, not actual values or defaults. This means the generated file parses using Python's standard-library \`tomllib\` while making no owner claim simply by being generated. The user replaces a comment with a real typed value only when they can supply an appropriate source or owner statement.

## Applicability

The renderer consumes the registry's declarative \`FieldSpec.applicability\` structure:

- \`{"all": [...]}\` includes a field only when every predicate evaluates true. An empty \`all\` list is true.
- \`{"any": [...]}\` includes a field when at least one predicate evaluates true.
- Each predicate identifies a \`field_path\`, an \`operator\`, and a \`value\` for comparisons.

Supported operators are \`equals\`, \`not_equals\`, \`in\`, \`not_in\`, \`exists\` and \`not_exists\`. Paths are resolved against the supplied \`task_context\` first, then the separately supplied Project Profile. An explicit \`task_context.\` or \`profile.\` prefix selects one context directly. A missing value makes comparison predicates unknown; unknown predicates are not treated as true, so an uncertain field is omitted rather than shown as applicable.

The renderer never evaluates Python expressions or imports code from a pack. Applicability must already have passed the Schema Pack validator.

## Types, arrays and object schemas

Scalar types, scalar arrays and objects receive TOML-specific guidance. Array fields preserve their \`items_type\`. Field descriptions, units, allowed values, constraints, scope dimensions, target stage, missing behavior, owner-confirmation requirement and evidence policy are included as comments.

An object field has an explicit schema state:

- \`{"status":"unspecified"}\`: preserve the object as opaque and pending; do not invent member names or values.
- \`{"status":"referenced","schema_id":"...","schema_version":"..."}\`: resolve only that exact schema ID/version from the selected pack's \`object_schemas\`.

For a referenced object, the renderer lists only the declared \`ObjectMemberSpec\` fields and marks required members. It does not infer additional members. Object arrays retain their exact object-schema reference and item type; members are not incorrectly flattened into a single object table.

A referenced schema that cannot be found by its exact ID/version is an error, not a reason to guess or select another version.

## Project Profile handling

The Project Profile is a separate input. Its identity/version can be written as metadata pointers, and its context may participate in explicit applicability checks. Its scientific values are never copied into owner-populated TOML fields.

This distinction is intentional: a Profile fact is not an owner claim, and neither is approval. Evidence and independent DecisionRecords follow the existing compiler and Manifest contract.

## Determinism and safety

For identical pack, Profile and task-context inputs, the renderer returns byte-identical text. It sorts canonical field paths and object members, serializes comment metadata with stable key ordering and does not emit timestamps or random identifiers.

The output must parse with standard-library \`tomllib\`. Parsing establishes only syntactic validity. Schema validation, evidence validation, conflict reconciliation, DecisionRecord validation and staged readiness remain compiler responsibilities.
