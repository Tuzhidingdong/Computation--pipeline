# Generic CP2K OT / spin-print / walltime / restart policy

Status: `REFERENCE_POLICY` / non-authoritative execution aid. Nothing in this
module grants scientific approval or execution authorization.

## Scope

`pipeline_contracts/cp2k_input_policy.py` is a pure, deterministic policy and
text-rewrite layer. It contains **no molecule, composition or system identifier**.
All decisions come from generic system electronic properties, explicit caller
strategy, and the declarative `cp2k_input_generation_policy` block in
`pipeline_contracts/scientific_planning/dft_profiles/cp2k_physics_hpc_rules.json`.

## 1. Solver and spin population

- Non-periodic molecules, insulating finite clusters and `COORDINATION_COMPLEX`
  systems prefer `&OT` with `MINIMIZER CG|DIIS`, `PRECONDITIONER FULL_ALL` and
  `&OUTER_SCF`, with `&SMEAR` / `ADDED_MOS` removed. This includes open-shell and
  broken-symmetry (`&BS`) declarations: integer occupations prevent spin-collapse.
- Truly metallic clusters and periodic metals keep the explicit
  `DIAGONALIZATION` + `SMEAR` route. An explicit owner `is_metal`, narrow band gap,
  `strict_diagonalization`, or unlocked-metal group policy also selects that route.
- Every `UKS=True` deck receives `&MULLIKEN` and `&HIRSHFELD` under
  `&FORCE_EVAL/&DFT/&PRINT` (never under a nested `&SCF/&PRINT`). Re-application is
  idempotent.

## 2. Walltime and soft timeout

- `estimate_cp2k_walltime()` uses only atom count, `UKS`, and the normalized task
  type (`SP`/`ENERGY`, `GEO_OPT`, `VIB`, `TS`), with a transparent formula and
  round-up. A 70+ atom open-shell optimization receives hours, not 30 minutes.
- An owner-provided `walltime_seconds` is authoritative; the estimate is not an
  allocation promise.
- `&GLOBAL` receives `WALLTIME max(300, slurm_seconds - 600)`, leaving a ten-minute
  safety buffer for CP2K to write `*-1.restart` and `*-RESTART.wfn` before the
  scheduler kill. Insertion is idempotent and replaces an existing value.

## 3. Immutable resume-from-restart binding

- A parent binding carries `artifact_id`, `sha256`, `parent_run_id`, `role` and
  `file_name`, plus an optional canonical four-field `object_ref`.
- `restart` binds the top-level `&EXT_RESTART / RESTART_FILE_NAME`; `wfn`
  rewrites or inserts `SCF_GUESS RESTART` inside `&SCF` and writes
  `WFN_RESTART_FILE_NAME` directly inside `&DFT` (never inside `&SCF`).
  Legacy misplaced WFN directives are removed and the binding is idempotent.
- Fail closed on missing/mismatched SHA-256, missing or unexpected
  `parent_run_id`, noncanonical `object_ref`, unsafe path-like file names, or a
  missing target section. The new Run keeps its own independent immutable digest;
  parent digests are recorded as verified lineage only.

## CLI

`project prepare-inputs ... --resume-from-restart <binding.json> [--parent-run-id <id>]`
validates and binds the parent artifacts into the generated decks. The JSON file
may contain `restart_artifact` and/or `wfn_artifact`; every binding is checked
before any deck is registered.


## Runtime watchdog

Runtime pathology detection and bounded fail-fast recovery are specified in
CP2K_RUNTIME_WATCHDOG_AND_FAIL_FAST.md. The watchdog is read-only; scheduler
cancellation and any resubmission remain on configured native HPC and the existing
--authorize-submit paths.

## 4. Bounded SCF/OT runtime overrides

The runtime/plan override allow-list accepts `eps_scf`, `outer_scf_eps_scf` and
`ot_linesearch` in addition to the existing recovery fields. They update the direct
`&SCF/EPS_SCF`, nested `&SCF/&OUTER_SCF/EPS_SCF` and `&SCF/&OT/LINESEARCH`
keywords idempotently. OT line-search values are limited to `2PNT`, `3PNT` and
`GOLD`. For an input deck declaring `RUN_TYPE GEO_OPT`, `eps_scf` values coarser
than `5.0E-5` are rejected; geometry optimization must retain a force-safe SCF
threshold. This input policy does not prescribe a final single-point threshold or
authorize execution.


### Shared-filesystem parent restart paths

A parent artifact may optionally declare `shared_filesystem_path` (or
the canonical alias `cp2k_path`). It must be a normalized absolute POSIX path
on the target CP2K shared filesystem, contain no whitespace or traversal
segments, and have the same basename and restart/WFN suffix as the verified
artifact. The ordinary local artifact SHA-256, parent Run ID, role, and
ObjectRef checks remain mandatory. When the shared path is mounted in the
binding environment, its own bytes are SHA-256 checked too. CP2K then receives
the absolute path in `&EXT_RESTART/RESTART_FILE_NAME` or directly in
`&DFT/WFN_RESTART_FILE_NAME`; without the explicit field, existing basename
behavior is unchanged.
