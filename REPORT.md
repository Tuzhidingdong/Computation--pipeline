# Local ORCA 5.0.4 / LAMMPS 4 Jul 2026 MVP Acceptance

- **Date:** 2026-12-12 (QA branch suffix `20261211`)
- **Mode:** tester-only; no source or product-branch changes
- **QA branch:** `qa/local-orca-lammps-mvp-acceptance-20261211`
- **QA branch base:** `Computation--pipeline` `origin/main` = `b834b73556f7993cc30859752144be1399837f1c`
- **Path policy:** local absolute path prefixes are replaced by aliases (`<ORCA_HOME>`, `<LAMMPS_HOME>`, `<POTENTIALS>`). No credentials are reproduced.

## 1. Baseline and code under test

### 1.1 Baseline discrepancy (must read)

The requested state - "latest `main` with PR #400 and PR #401 merged" - **does not exist in the local repository**. `origin/main` is `b834b735`, and it contains neither PR:

| Check | Result |
|---|---|
| `origin/main` | `b834b73556f7993cc30859752144be1399837f1c` |
| PR #400 head | `887295e71287e62016a497e86292dfda102af7b8` |
| PR #401 head | `70dfed6463549d5132f491645e765c55b0bc1fe7` |
| PR #400 ancestor of `origin/main`? | **No** |
| PR #401 ancestor of `origin/main`? | **No** |
| PR #401 based on `origin/main`? | **Yes** (`main` is an ancestor of PR #401) |

`origin/main` has only the CP2K parser and CP2K input backend; there is no `orca.py` or `lammps.py` under `pipeline_contracts/input_backends/`, and no ORCA/LAMMPS parser registration.

To avoid fabricating a merged baseline, the acceptance was executed in **detached, throwaway worktrees** at the actual PR heads:

- **Primary acceptance tree:** PR #401 head `70dfed64`, which contains both the ORCA and LAMMPS input backends and both reporting parsers. It is based on `origin/main`.
- **ORCA cross-check:** PR #400 head `887295e7`, which contains the standalone ORCA backend/parser work.

No product branch was merged, moved, or modified.

### 1.2 Local runtime

| Tool | Version | Notes |
|---|---|---|
| ORCA | 5.0.4 | `<ORCA_HOME>\orca.exe`, MS-MPI 10 build |
| Microsoft MPI | 10.1.12498.18 | `mpiexec` |
| LAMMPS | 4 Jul 2026 | `<LAMMPS_HOME>\bin\lmp.exe`, serial MPI STUBS build |
| LAMMPS packages | 79 installed | `ML-MACE` absent |

## 2. ORCA 5.0.4 real-machine acceptance

### 2.1 Input generation

`OrcaCalculationInputBackend.generate_input()` was called with an explicit `orca_version_dialect="orca_5"` and `nprocs=1` (maxcore 500 MB), B3LYP/def2-SVP, charge 0, multiplicity 1, gas phase (`solvent="none"`), H2 at 0.74 Angstrom, operation `orca.sp`.

Generated deck:

```text
# pipeline_orca_version_dialect=orca_5
! B3LYP def2-SVP SP TightSCF
%pal
  nprocs 1
end
%maxcore 500
* xyz 0 1
H    0.000000000000  0.000000000000  0.000000000000
H    0.000000000000  0.000000000000  0.740000000000
*
```

### 2.2 Execution

`orca.exe h2.inp` completed with return code **0**. On this Windows build ORCA streams its output to stdout and does not create `h2.out` by itself; the captured stdout was persisted as `h2.out` (34,865 bytes) and fed to the parser.

### 2.3 Parsing result

`default_parser_registry().parse("ORCA", output, deck)`:

| Required field | Natural inference | With explicit `operation="orca.sp"` |
|---|---|---|
| Version `5.0.4` | **PASS** (`5.0.4`, dialect `orca_5`) | **PASS** |
| `ORCA TERMINATED NORMALLY` | **PASS** (`completion_marker_seen=True`) | **PASS** |
| `FINAL SINGLE POINT ENERGY` | **PASS** (`-1.166872638159` hartree, state `MEASURED`) | **PASS** |
| `COMPLETED_CONVERGED` | **FAIL** (`COMPLETED_NOT_CONVERGED`) | **PASS** (`COMPLETED_CONVERGED`) |
| SCF converged | `True` | `True` |
| Section family | `OPTIMIZATION` (wrong) | `STATIC_SINGLE_POINT` (correct) |

The same behavior was reproduced on PR #400 head `887295e7` (energy `-1.166872638156` hartree), so it is not specific to PR #401.

### 2.4 Defect finding

`pipeline_contracts/orca_reporting.py::_operation()` searches the first 12,000 characters of the output for `\bOPT\b|OPTIMIZATION` when no explicit operation is supplied. The real ORCA 5.0.4 citation banner contains, among others:

- `Christoph Riplinger : Optimizer, TS searches, ...`
- `Stefan Grimme ... : VdW corrections, initial TS optimization,`
- `FAccTs GmbH ... : IRC, NEB, NEB-TS, DLPNO-Multilevel, CI-OPT`
- `ML-optimized integration grids`

The single-point output is therefore classified as `orca.opt`; because no optimization-convergence marker exists, the report becomes `COMPLETED_NOT_CONVERGED`. Passing the plan-owned operation explicitly fixes the result. Suggested fix: prefer the explicit operation/plan metadata, or restrict inference to ORCA's actual task banner rather than the citation block.

**ORCA verdict: PARTIAL_PASS_WITH_DEFECT.** All four required scientific fields parse exactly, but `COMPLETED_CONVERGED` requires an explicit `operation="orca.sp"` on this real output.

## 3. LAMMPS 4 Jul 2026 real-machine acceptance

### 3.1 Version probe

`LAMMPSCalculationInputBackend().probe_version({"executable_path": "<LAMMPS_HOME>\\bin\\lmp.exe"})`:

```json
{"status": "PASS", "version": "4 Jul 2026", "source": "lmp -h", "returncode": 0}
```

### 3.2 Dry-run input generation with a real EAM potential

- Potential: `Cu_u3.eam` from `<POTENTIALS>`
- Size: 36,893 bytes
- SHA-256: `1a88cbaf2282b55059965723405fbbdebdb4285869e4fbe3d62b90af0f2db47f`

`prepare_calculation_input(..., context={"runtime_packages": <79 real packages>, "dry_run": True})` returned:

| Field | Result |
|---|---|
| `technical_validation_status` | **PASS** |
| Generated artifacts | `structure_data`, `potential` |
| `structure.data` SHA-256 | `4e9146fa03e91980dee40fe2e998b2b612368e38ddd21901fd9767b58629add3` |
| Copied potential SHA-256 | `1a88cbaf...2db47f` (matches source) |

Generated `in.lammps`:

```text
# Generated by Computation--pipeline LAMMPS backend
# pipeline operation: lammps.minimize
clear
units metal
dimension 3
boundary p p p
atom_style atomic
read_data structure.data
pair_style eam
pair_coeff * * Cu_u3.eam
thermo 10
thermo_style custom step temp pe etotal press vol
# production command: minimize 1e-08 1e-08 100 200
run 0
```

### 3.3 Real `lmp.exe -in in.lammps` run

Return code **0**; `log.lammps` 3,125 bytes. Thermo row:

```text
Step Temp PotEng TotEng Press Volume
0    0    -2.0444065 -2.0444065 -2355.6144 1000
```

The log contains `Total wall time: 0:00:00`.

### 3.4 Parsing result

`default_parser_registry().parse("LAMMPS", log, in.lammps)`:

| Field | Result |
|---|---|
| `engine_version` | **4 Jul 2026** |
| `status` | **COMPLETED** |
| `completion_marker_seen` | **True** (driven by the `Total wall time` footer) |
| `gating_status` | **PASS** |
| Thermo rows | **1** (step 0, temp 0, poteng/toteng `-2.0444065`, press `-2355.6144`, vol `1000`) |
| Total energy | `MEASURED`, `-2.0444065` eV |
| Alerts | none |

### 3.5 ML-MACE fail-closed case

A `lammps.nvt` request declaring `family="mace"`, `required_packages=["ML-MACE"]` and `model_family="ML-MACE"` was prepared against the **real** Windows package inventory (no `ML-MACE`). Result:

```text
CalculationInputError: MISSING_LAMMPS_PACKAGE
target LAMMPS runtime has not declared package support for: ML-MACE
```

**LAMMPS verdict: PASS.**

## 4. Summary

| Acceptance | Verdict |
|---|---|
| ORCA 5.0.4 input generation (`orca_5`, nprocs=1) | PASS |
| ORCA real H2 single point | PASS (return code 0) |
| ORCA version / termination / energy parsing | PASS |
| ORCA `COMPLETED_CONVERGED` without explicit operation | **FAIL** (defect: SP misclassified as OPT) |
| ORCA `COMPLETED_CONVERGED` with `operation="orca.sp"` | PASS |
| LAMMPS probe `4 Jul 2026` | PASS |
| LAMMPS dry-run data + SHA-bound EAM potential | PASS |
| LAMMPS `run 0` execution | PASS |
| LAMMPS version / thermo / wall-time parsing | PASS |
| ML-MACE fail-closed | PASS (`MISSING_LAMMPS_PACKAGE`) |

Overall: **ACCEPTANCE_COMPLETE_WITH_ONE_ORCA_DEFECT** - LAMMPS MVP passes; ORCA MVP passes all scientific fields but fails status inference unless the operation is passed explicitly.

## 5. Limitations and non-actions

- No HPC job was submitted; all execution was local read-only acceptance work.
- The local LAMMPS build is serial (`MPI STUBS`), so no MPI scaling was tested.
- ORCA output on this Windows build goes to stdout; no native `.out` file is produced.
- The requested merged baseline was unavailable; testing used PR heads, documented above.
- No source, configuration or test file was modified. Only `REPORT.md` and `evidence.json` are added on the QA branch.
