# Task Schema Pack contract (format 1.0.0)

This package defines reusable field semantics. A Task Schema Pack is not a Project
Profile, an owner Intake, or a project adapter. It contains field definitions and
validation policy only; it must not carry project identity, Profile values, selected
systems, work-package values, resolver decisions, defaults, or executable expressions.

## Public Python API

The package is intentionally local to pipeline_contracts.intake; this lane does not
modify the root pipeline_contracts exports.

- load_schema_pack(path_or_mapping) -> SchemaPack reads JSON data only, validates
  the pack and returns recursively immutable data models.
- validate_schema_pack(mapping) -> tuple[str, ...] returns deterministic structural
  diagnostics. An empty tuple means the document conforms to the supported contract.
- get_field_spec(pack, canonical_field_path) -> FieldSpec | None performs exact,
  read-only path lookup.
- SchemaPackRegistry.register(pack), .get(pack_id, version), .require(...) and
  .versions(pack_id) provide exact-version registry operations. There is no implicit
  latest-version fallback.
- validate_field_value(pack, path, value) and validate_field_values(pack, values)
  apply the declared scalar, array, enum, range, length and referenced-object checks.
  An object schema marked unspecified is type-checked as an object only; no member
  names or shapes are inferred.

Schema format version 1.0.0 uses JSON, strict metadata keys, a stable
schema_pack_id + schema_pack_version, canonical field_path values, declarative
applicability predicates, explicit scope dimensions, target stage, missing behavior,
owner-confirmation policy, evidence policy and optional deterministic constraints.
Supported field types are string, integer, number, boolean, object, array, and the
corresponding primitive array types. Arrays declare their item type. Object fields
must declare either an unspecified state or an exact referenced object schema ID
and version.

Applicability is data, not code: all or any lists of predicates may use only
equals, not_equals, in, not_in, exists and not_exists. No Python expressions,
module paths, imports, callbacks or dynamic code are loaded or evaluated.

## CORR v4.1 compatibility mapping note (no migration in this lane)

The read-only baseline catalog at
projects/corr_dft_v4_1/intake_field_catalog.json contains **190 canonical field
paths**. The generic contract can represent them one-to-one without renaming or
flattening: copy each catalog path verbatim to field_path, retain its field type
(where an array-like catalog type is represented by the matching primitive array type),
carry its unit and allowed values, and translate its stage, missing behavior,
applicability and scope metadata into the corresponding declarative pack properties.
The catalog path syntax used by all 190 entries is supported by the canonical path
grammar in this contract.

The catalog's profile_path is a Project Profile binding concern, not a Task Schema
Pack value. It remains with the future project adapter/Profile reconciliation layer;
it must not cause a Profile value to be copied into an owner Intake claim. The catalog's
project identity, concrete system/WP names and resolver decisions likewise stay out
of the generic registry.

The same baseline records **41 object fields** with zero supported member schemas and
41 unspecified_pending audit states. This lane does not migrate or infer those
members. When an object field is eventually represented in a pack before an
authoritative member contract exists, it uses an explicit unspecified object-schema
state; it remains opaque and cannot be treated as a validated member-level scientific
claim. Only an explicitly versioned, independently defined object schema may use a
referenced state.

The synthetic pack in schemas/synthetic_non_corr.schema-pack.json is clearly labeled
as synthetic and exists only to exercise the neutral API. It contains no real system,
project, chemistry or scientific parameter values.
