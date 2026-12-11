# Multi-engine backend architecture

## Scope and stage boundary

This document defines the shared contracts for calculation engines. It does
not claim that ORCA or LAMMPS input generation, parsing, execution, or reporting
is implemented. This delivery is a registry and dispatch foundation only.

The following identifiers are independent and must not be conflated:

| Field | Meaning | Example |
|---|---|---|
| `engine_name` | Scientific calculation engine | `cp2k`, `orca`, `lammps` |
| `input_backend_id` / CalculationInput `backend_id` | Input parser/validator/generator plugin | `cp2k`, `orca`, `lammps` |
| `execution.backend` / HPC `backend_id` | Execution provider or cluster adapter | `beilong`, `ucas` |
| `calculation_operation` | Engine-scoped task identifier | `orca.freq`, `lammps.npt` |
| `format_id` | Engine-owned input/output format identifier | `orca_input`, `lammps_input` |

The input backend is selected explicitly by `execution.input_backend_id`.
An execution/HPC backend is selected independently. No dispatcher may infer
that an ORCA or LAMMPS request should be sent to CP2K.

## Capability registry

`pipeline_contracts/scientific_planning/engines/capability_registry.json`
is the declaration source. `registry.py` is the query and compatibility
gate. Each engine task declaration records supported task types, model
families, prerequisites, expected outputs, integration status, and
runtime-version policy.

- CP2K retains its existing registered capabilities and adapter status.
- ORCA is categorized as `quantum_chemistry` / `finite_system`; it declares
  `orca.sp`, `orca.opt`, and `orca.freq`. `PERIODIC_SLAB` and
  `PERIODIC_BULK` are rejected, not translated into a finite model.
- LAMMPS is categorized as `classical_md`, `reactive_md`, and `mlip_md`;
  it declares `lammps.minimize`, `lammps.nvt`, and `lammps.npt`.
  A force-field declaration is mandatory. Style-specific coefficients,
  potential files, model weights, atom-type mapping and ensemble controls are
  explicit dependencies, never implicit defaults.

A capability declaration is not an implementation claim. The current ORCA and
LAMMPS entries have `NOT_INTEGRATED` status and do not allow real execution.

## Input backend interface

The neutral interface remains in `pipeline_contracts/calculation_input.py`:

- `BackendCapability` declares backend ID, formats, operations and optional
  capabilities.
- `CalculationInputBackend` defines parse, validate and plan-validation
  contracts.
- `register_calculation_input_backend()` is the extension seam for a real
  implementation.
- `prepare_calculation_input()` resolves one explicit backend, validates
  existing user-supplied bytes or calls only that backend's declared generator,
  and records the exact SHA-256.
- `CalculationInput` remains an engine-neutral identity record. Its
  `backend_id` refers to the input backend, not the HPC provider.

CP2K remains the only implemented built-in input plugin in this stage.
The ORCA/LAMMPS declarations reserve their IDs and task ownership but expose
no parser, validator, generator or executable probe. Attempting to prepare
either engine currently raises `UNSUPPORTED_ENGINE_CAPABILITY` before file
parsing or generation. Unknown operations and format/backend mismatches also
fail closed. There is no fallback path to CP2K.

## Reporting and collection

`ParserRegistry` dispatches by normalized engine name and forwards the
selected `engine_name` to parsers that accept it. Older parser signatures that
do not accept the keyword remain supported. The default registry contains
CP2K only; an ORCA/LAMMPS parser must be explicitly registered before it can
be used.

`collection_and_parser_adapter.py` currently provides a CP2K-specific
normalizer. Its `engine_name` argument is checked and retained in the report;
non-CP2K engines must use the engine parser registry rather than being parsed
through CP2K heuristics.

## HPC contract

The HPC callable's `backend_id` continues to identify the cluster/provider.
The separate `engine_name` field is included in calculation-specific callable
requests and retained in adapter task context. The
`calculation_operation` prefix is checked against an explicitly supplied
engine name. For compatibility, legacy CP2K-only task payloads can still infer
CP2K from their operation; an explicitly selected non-CP2K engine without an
operation is blocked rather than defaulted to CP2K.

## Wave plan

**Wave 0 — local probe only.** Collect actual executable identities, installed
versions, supported input/output dialects, package availability, local parser
behavior and HPC launch constraints. No engine-specific syntax/version is
assumed in this architecture stage.

**Wave 1 — ORCA.** Implement parser/validator/generator and output parser only
against the Wave 0 evidence; preserve the finite-system model-family gate.

**Wave 2 — LAMMPS.** Implement task-specific script generation, force-field
dependency custody and output parsing only against the Wave 0 evidence.
Classical, reactive and MLIP potential routes must remain explicit and
independently validated.

Each wave must add backend-specific fixtures and Windows/Ubuntu CI coverage.
No software version or syntax compatibility is declared until it is probed.
