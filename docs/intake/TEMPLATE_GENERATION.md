# Schema-driven Intake TOML generation

## API

The public renderer is:

generate_intake_template(*, schema_pack, project_profile=None, task_context=None) -> str

It consumes a validated, versioned Task Schema Pack through read-only structural access. The renderer does not load arbitrary modules, execute pack-supplied code, mutate the pack or replace the Registry's validation.

The pack supplies:
- schema_pack_id and schema_pack_version;
- fields, represented as field-spec objects or a mapping keyed by canonical path;
- each field's field_path (or path), type, description, optional unit, allowed values/constraints, scope dimensions, applicability, stage, missing behavior, owner-confirmation requirement and optional object schema.

The pack's published schema contract remains authoritative. The renderer rejects missing identities, duplicate paths, invalid path trees, unknown field types and unsupported applicability predicate forms.

## Output layout

The template starts with generic root metadata, separate from task-specific fields:

- intake_schema_version;
- schema_pack_id;
- schema_pack_version;
- optional project_id;
- optional profile_version.

The remaining comments and TOML table paths come only from applicable fields in the selected pack. Canonical paths are retained. Table and key names are quoted when TOML requires it. Fields are ordered deterministically.

No field placeholder is an actual value. Placeholders remain comments so that a generated template cannot accidentally assert a default or owner claim. A template with only metadata and commented fields is valid TOML and can be parsed by Python's standard-library tomllib.

## Applicability

A field without a predicate is included. An explicit boolean predicate is honored. For declarative mapping predicates, the renderer supports:
- all: every child predicate must be true;
- any: at least one child predicate must be true;
- not: logical negation;
- path (or context_path) with exactly one of equals, not_equals, in or exists.

Paths are resolved against task_context by default. Prefix a path with task_context. or profile. to select its source explicitly. Missing predicate context is treated as unknown and the field is omitted. The renderer never evaluates Python expressions or imports code from a pack.

A list/string applicability value may describe applicable scopes or tags; it is preserved as field metadata and is not interpreted as an executable condition.

## Types and object schemas

String, integer, number, boolean, arrays and objects map to TOML guidance. Descriptions, units, allowed values, constraints, scope dimensions, stage, missing behavior and owner-confirmation requirements are rendered as comments.

Object members are expanded only when the pack explicitly declares their schemas. An object with an unspecified_pending or other unsupported schema state remains an empty/pending table with that status preserved. The renderer does not infer member names, nested values, coordinates, graph edges, parameters or other object content.

## Project Profile handling

The Project Profile is a separate input. Its identity/version can be written as metadata pointers, and its context may participate in explicit applicability checks. Its scientific values are never copied into owner-populated TOML fields.

This distinction is intentional: a Profile fact is not an owner claim, and neither is approval. Evidence and independent DecisionRecords follow the existing compiler and Manifest contract.

## Determinism and safety

For identical pack, Profile and task-context inputs, the renderer returns byte-identical text. It sorts field paths and object properties, uses stable JSON formatting for comment metadata and does not emit timestamps or random identifiers.

The output must parse with standard-library tomllib. Parsing establishes only syntactic validity. Schema validation, evidence validation, conflict reconciliation, DecisionRecord validation and staged readiness remain compiler responsibilities.
