# CalculationInput backend contract

## Responsibility boundary

The calculation-input interface separates the generic project/run contract from
engine-specific input syntax and the execution environment.

| Component | Owns | Does not own |
|---|---|---|
| `CalculationInput` | Input identity, Run/target binding, source reference, file locator/size/SHA-256, source-structure reference and technical validation status | Artifact registry custody, USER_SUPPLIED package custody, Owner approval, user execution confirmation, scheduler state |
| Generic backend registry/dispatcher | Backend discovery, format/capability checks, parser/validator/generator dispatch and fail-closed behavior | Engine keywords, scientific defaults, HPC host selection |
| CP2K input backend | CP2K `.inp` parser, CP2K method/stage constraints, input lint delegation, CP2K deck generation and executable-version probe | Project Run lifecycle, Artifact registration, scientific approval, HPC submission |
| Execution adapter | Backend-specific staging/submission/runtime | Input format selection or scientific inference |
| #245 USER_SUPPLIED integration | User package intake, file custody, explicit execution confirmation and Workflow/HPC handoff | Reimplementing input parser/validator/generator or taking over CP2K syntax |

The `execution.input_backend_id` field selects an input backend. The existing
`execution.backend` field remains the execution-adapter/HPC binding (for
example, a cluster adapter). They are intentionally independent.

The existing `PreparedInputHandoff` is a compatibility contract for the
previous CP2K prepared-input runtime path. It is not the generic CalculationInput
schema and is not the authority for backend selection.

## Generic input identity

A CalculationInput record has this shape:

~~~json
{
  "schema_version": "1.0.0",
  "input_id": "calc-input-<sha-prefix>",
  "run_id": "project-run-id",
  "target_id": "target-id",
  "backend_id": "cp2k",
  "format_id": "cp2k_input",
  "source": {
    "kind": "USER_SUPPLIED",
    "package_ref": "reference-owned-by-issue-245"
  },
  "file": {
    "artifact_id": "registered-input-artifact",
    "path": "resolved-local-input.inp",
    "size_bytes": 1234,
    "sha256": "<64-character-sha256>"
  },
  "structure_ref": {
    "artifact_id": "registered-source-structure",
    "sha256": "<64-character-sha256>"
  },
  "validation_status": "NOT_VALIDATED"
}
~~~

The generic fields deliberately make no assumptions about DFT, SCF, basis or
pseudopotential keywords. A file's source may be user supplied, imported or
generated; custody and immutable Artifact registration remain with the
existing upstream service.

Allowed technical validation statuses are `NOT_VALIDATED`, `PASS`, `FAIL` and
`BLOCKED`. The owning Run/package preview state remains
`PREVIEW_NOT_FOR_EXECUTION`; this input contract does not replace or mutate it.
A parser/linter PASS means only that the
selected backend's declared technical checks passed. It does not mean that a
scientific reviewer approved the method, an Owner authorized execution, a user
confirmed submission, or a calculation completed.

## Backend interface and dispatch

A registered backend declares:

- stable `backend_id` and backend implementation version;
- supported input formats and calculation operation IDs;
- optional capabilities such as `generate_input` and executable version probing;
- parser, validator/linter, version probe and backend-owned plan validation;
- a generator only when it explicitly declares that capability.

`prepare_calculation_input()` implements the shared policy:

1. Validate the complete CalculationPlan and resolve exactly one registered backend.
2. With an existing input file, validate the generic plan envelope and the backend's supplied-input requirements (for CP2K, its target operation and declared version), then parse/lint the actual deck. Generation-only method fields are not required; the generator is never called.
3. Without an existing input file, require the complete backend plan (including CP2K method/structure settings), then call the selected backend generator only when the backend declares generation support; create the output exclusively, never overwriting an existing file.
4. Re-hash the exact bytes and emit the neutral CalculationInput record.
5. Unknown backend, wrong format, malformed input, unavailable linter, failed lint or incompatible observed runtime version remain blocked/failed. No alternate backend or default is guessed.

Runtime version probing is opt-in at this preparation seam because a local
preview may run on a machine without the target engine executable. When a
runtime version is observed or probed, it is compared against the stage's
explicit `tool_version`; mismatch fails closed.

## CP2K plugin

The CP2K plugin owns the CP2K method field set and validation rules, section /
`RUN_TYPE` parsing, GEO_OPT/ENERGY stage requirements, deck rendering and the
version probe. It delegates full CP2K deck linting to the existing pinned
chem-scitoolkit `validate_cp2k_input` API (or an explicitly injected equivalent).
If that linter is unavailable, the plugin reports BLOCKED; the lightweight
section scanner is not represented as a full CP2K semantic linter.

The existing chem-scitoolkit integration is still revision-pinned and clean-tree
checked. The plugin does not vendor it, install dependencies, run CP2K, contact
HPC, or submit a scheduler job.

## Relationship to Issue #245

`validate_user_supplied_handoff()` is the read-only validation entry point for the current
#245 case handoff. It projects the package-relative deck into the neutral contract, verifies the deck SHA, and runs the selected backend parser/linter on the same file. It rejects symlink
traversal, verifies the exact deck SHA-256 and maps its Run/case/Artifact lineage.
It deliberately requires the caller to choose `input_backend_id` and `format_id`
separately from the existing handoff `backend_id` (the execution/HPC adapter). It
does not copy authorization IDs/digests or register/copy files. Its default
technical state is `NOT_VALIDATED`; the input backend must parse/lint the bytes
before a technical PASS can be recorded.

Issue #245 remains the sole owner of USER_SUPPLIED package intake, immutable
file/Artifact custody, explicit submission authorization and Workflow/HPC
execution. It can consume the returned `calculation_input` object after its
existing intake and registration steps. This contract does not create a second
package, registry, approval or authorization object. Existing input bytes are
reused and validated; they are never regenerated merely because a project
contains a complete CalculationPlan.
