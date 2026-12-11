# Local LAMMPS / ORCA Environment and Upstream Capability Audit

- **Date:** 2026-12-11
- **Mode:** tester-only, read-only
- **QA branch:** `qa/local-lammps-orca-env-audit-20261211`
- **Deliverable base:** `Computation--pipeline` at `43a10098` (`pr305head`); the expected baseline `b834b735` is **not present** in any local object database.
- **Path policy:** absolute local path prefixes are replaced by aliases (`<WORKSPACE>`, `<ORCA_HOME>`, `<LAMMPS_HOME>`, `<MULTIWFN_HOME>`). No credentials are reproduced.

## 1. Scope and method

The audit covers:

1. local repository HEAD/branch baselines for `Computation--pipeline`, `Data_analysis`, `Beilong_HPC` and `UCAS_hpc`;
2. local runtime probes for ORCA, its MPI dependency, `orca_2mkl`, Multiwfn and LAMMPS;
3. a read-only capability audit of LAMMPS/ORCA parsers, Slurm templates and schemas in the upstream repositories.

Only read-only commands were used locally. No calculation was started, no Slurm job was submitted, and no audited repository was modified. The HPC section reports evidence already recorded in the local HPC repositories; no live SSH session was opened in this audit (see Section 7).

Status vocabulary: `AVAILABLE`, `NOT_AVAILABLE`, `AVAILABLE_DOCUMENTED`, `VERSION_NOT_RECORDED`, `NOT_FOUND`, `PLANNED_ONLY`, `BASELINE_MISMATCH`, `NOT_LIVE_PROBED`.

## 2. Repository baselines

| Repository | Local checkout | HEAD SHA | Branch state | Working tree |
|---|---|---|---|---|
| `Computation--pipeline` | primary checkout | `43a100989ffe99b043fc7eb81dfd7262f2f4ee79` | `pr305head` | untracked `test_output/`, `test_state.db` |
| `Beilong_HPC` | primary checkout | `4584061032d104f7c588481841981aba86a8f3f6` | detached HEAD | untracked `route.txt` |
| `UCAS_hpc` | primary checkout | `ebde5c1e76432d7e0d6728da804fb62dc5f84583` | `main` (tracks `origin/main`) | modified `.agents/skills/hpc-remote-workflow/scripts/hpc_job_record.py`; multiple untracked smoke-test outputs |

`Computation--pipeline` baseline check:

- Expected: `b834b735`
- Observed: `43a10098`
- `git cat-file -t b834b735` -> `NOT_FOUND` (also checked in `Beilong_HPC`, `UCAS_hpc` and all local `Data_analysis` checkouts)
- Result: **BASELINE_MISMATCH**

`Data_analysis` has **no canonical top-level checkout** in this workspace. Six local checkouts were found, all on detached HEAD and clean:

| Checkout label | HEAD SHA | Branch |
|---|---|---|
| `outputs/audit_real_upstream_20261129/repos/data_analysis` | `489ac0da2999e002add50d8181d8cb92274c7d05` | detached HEAD |
| `outputs/pipeline_pr9_artifact_chain_20261128/data_analysis` | `489ac0da2999e002add50d8181d8cb92274c7d05` | detached HEAD |
| `outputs/pr10_real_da_acceptance_20261129/data_analysis` | `489ac0da2999e002add50d8181d8cb92274c7d05` | detached HEAD |
| `outputs/wp3_v2_bench_20261211/repos/Data_analysis` | `805a9cb657d6ad222c1ada6926179aafc5f4987e` | detached HEAD |
| `outputs/wp3_v3_bench_20261211/repos/Data_analysis` | `b1f6915e5478e1a6c8e3167a05d9ee268e4935b3` | detached HEAD |
| `outputs/wp3_v4_bench_20261211/repos/Data_analysis` | `f5328cff18fc73aed1ce2d774ddd1aac79ede344` | detached HEAD |

The newest checkout (`f5328cff`, `wp3_v4_bench_20261211`) is used as the representative `Data_analysis` baseline for the capability audit. All four distinct SHAs were searched and returned the same result for LAMMPS/ORCA (registry declarations only).

## 3. Local runtime probes

### 3.1 ORCA

| Item | Result |
|---|---|
| Status | **AVAILABLE** |
| Root alias | `<ORCA_HOME>` |
| Main executable | `orca.exe` |
| Companion executables | `orca_2mkl.exe`, `orca_2json.exe`, `orca_2aim.exe`, `orca_pltvib.exe`, `orca_plot.exe`, many `*_mpi.exe` variants |
| Version | **5.0.4** |
| Version evidence | distribution archives `orca_5_0_4_win64_msmpi10_part1.zip` / `part2` / `part3`; bundled `orca_manual_5_0_4.pdf`; `Third_Party_Licenses_5.0.pdf` |
| Runtime version probe | `NOT_PERFORMED` (would require an actual ORCA input/calculation) |
| `orca.exe` no-argument output | usage only: "This program requires the name of a parameterfile as argument" (no version banner) |
| MPI build | MS-MPI 10 (`msmpi10` archive naming, `*_mpi.exe` executables) |
| On `PATH` | no (`where.exe orca` -> not found); invoked by explicit path |

The version is therefore evidenced by the installed distribution artifacts, not guessed and not runtime-probed.

### 3.2 MPI dependency

| Item | Result |
|---|---|
| Microsoft MPI | **AVAILABLE**, `mpiexec` 10.1.12498.18 |
| OpenMPI (local) | **NOT_AVAILABLE** (`mpirun` not found; no OpenMPI installation detected in the standard program locations) |

### 3.3 ORCA auxiliary tools

| Tool | Result |
|---|---|
| `orca_2mkl` | **AVAILABLE**; executed with no arguments and printed its usage/options (`-mkl`, `-molden`, `-emolden`, `-gbw`, `-cim`) |
| Multiwfn | **AVAILABLE**; `<MULTIWFN_HOME>\Multiwfn.exe` (also on `PATH`); installation label **3.8 dev**; manuals `Multiwfn_3.8_dev.pdf` and `Multiwfn_manual_2026.11.3.pdf`; GUI not launched, so no runtime version probe |

### 3.4 LAMMPS

| Item | Result |
|---|---|
| Status | **AVAILABLE** |
| Root alias | `<LAMMPS_HOME>` |
| Binary | `bin/lmp.exe` only |
| `lmp_mpi` / `lmp_serial` | **NOT_AVAILABLE** (no such binaries in the installation) |
| Version | **4 Jul 2026** (`release / patch_4Jul2026-modified`) |
| MPI | **LAMMPS MPI STUBS** (serial executable); not linked to Microsoft MPI or OpenMPI |
| OpenMP | yes (OpenMP 5.2) |
| Accelerators | KOKKOS (OpenMP serial, double), OPENMP package; GPU package built with OpenCL (no compatible GPU present) |
| Compiler | MinGW-w64 64-bit 13.0 / GNU C++ 16.1.1, C++20 |
| FFT | FFTW3 (double), KISS for KOKKOS |

Installed packages reported by `lmp -h`:

```text
AMOEBA ASPHERE BOCS BODY BPM BROWNIAN CG-DNA CG-SPICA CLASS2 COLLOID COLVARS
COMPRESS CORESHELL DIELECTRIC DIFFRACTION DIPOLE DPD-BASIC DPD-MESO DPD-REACT
DPD-SMOOTH DRUDE EFF ELECTRODE EXTRA-COMMAND EXTRA-COMPUTE EXTRA-DUMP
EXTRA-FIX EXTRA-MOLECULE EXTRA-PAIR FEP GPU GRANSURF GRANULAR GRAPHICS
INTERLAYER KOKKOS KSPACE LEPTON MACHDYN MANIFOLD MANYBODY MC MDI MEAM MESONT
MGPT MISC ML-HDNNP ML-IAP ML-POD ML-RANN ML-SNAP ML-UF3 MOFFF MOLECULE MOLFILE
OPENMP OPT ORIENT PERI PHONON PLUGIN PTM QEQ QTB REACTION REAXFF REPLICA RHEO
RIGID SHOCK SMTBQ SPH SPIN SRD TALLY UEF VORONOI YAFF
```

Requested package checks:

| Package | Status |
|---|---|
| `MOLECULE` | AVAILABLE |
| `KSPACE` | AVAILABLE |
| `REAXFF` | AVAILABLE |
| `MANYBODY` | AVAILABLE |
| `EXTRA-PAIR` | AVAILABLE |
| `ML-IAP` | AVAILABLE |
| `ML-MACE` | **NOT_AVAILABLE** (not in the installed package list) |

Potential/force-field library:

- `LAMMPS_POTENTIALS` points to an existing directory under `<LAMMPS_HOME>`.
- Inventory summary: **286 files**.
- Most common extensions: `.ldd` (23), `.snap` (18), `.snapparam` (18), `.snapcoeff` (18), `.table` (12), `.tersoff` (11), `.alloy` (10), `.eam` (10), `.fs` (10), `.meam` (9), `.model` (8), `.cgdna` (8), `.descriptor` (7), `.ILP` (7), `.mliap` (6), `.agni` (6), `.rann` (5).
- Representative families present: EAM/EAM-alloy/FS, MEAM, Tersoff, SNAP, ReaxFF (`ffield.reax.*`, `ffield.ci-reax.CH`, `ci-reaxFF_ZBL.dat`), ML-IAP (`*.mliap`, `*.mliap.model`, `*.mliap.descriptor`), POD, RANN, UF3.
- No MACE model/potential file was found.
- `LAMMPS_PLUGIN_PATH` contains two existing plugin directories (4 files each), including the PLUMED plugin.

## 4. HPC nodes (documented status, not live-probed)

No SSH session was opened in this audit. The table records what the configured HPC repositories already document, with job IDs where available.

| Cluster | Software | Version | MPI / modules | Status | Evidence |
|---|---|---|---|---|---|
| UCAS-HPC | LAMMPS | **22Jul2025** | `lammps/22Jul2025`, oneAPI 2025.2 module path; OpenMPI 4.1.8 / 5.0.9 modules exist | **AVAILABLE_DOCUMENTED** | `lmp_mpi` smoke Job 172073 PASS |
| UCAS-HPC | ORCA | **6.1.0** | `orca/6.1.0` | **AVAILABLE_DOCUMENTED** | H2 HF/def2-SVP smoke Job 172080 PASS |
| BSCC-A | ORCA | **5.0.1** | `orca/5.0.1`; OpenMPI 4.1.5 / 5.0.6 documented for other modules | **AVAILABLE_DOCUMENTED** | H2 HF/STO-3G smoke Job 12476278 PASS |
| BSCC-A | LAMMPS | **VERSION_NOT_RECORDED** | "newest loadable lammps module" in the historical smoke script | **AVAILABLE_DOCUMENTED** | 256-atom LJ smoke Job 12476277 PASS |

Important: these are historical, checked-in results. They were not re-probed in this audit, and a module being present is not the same as a fresh runtime validation.

## 5. Upstream capability audit (read-only)

### 5.1 `Data_analysis` (representative checkout `f5328cff`)

**LAMMPS/ORCA parser implementations: `NOT_FOUND`.** Only registry declarations and documentation exist.

| Path | Kind | Detail |
|---|---|---|
| `registries/formats.json` | format registry | `lammps_output` (line 519): extensions `.log/.dump/.lammpstrj/.data`, candidates `MDAnalysis`, `ase`, `adapter_status: planned`, `validation: not_sample_validated` |
| `registries/formats.json` | format registry | `orca_output` (line 729): extensions `.out/.log`, candidates `cclib`, `orca-parser`, `adapter_status: planned`, `validation: not_sample_validated` |
| `registries/readers.json` | reader registry | `orca-parser` (line 533): `status: planned`, formats `orca_output` |
| `registries/readers.json` | reader registry | `cclib` (line 95): `status: candidate`, formats `orca_output`, `gaussian_output` |
| `registries/readers.json` | reader registry | `MDAnalysis` (line 324): `status: candidate`, formats include `lammps_output` |
| `registries/readers.json` | reader registry | `ase` (line 32): `status: candidate`, formats include `lammps_output` |
| `docs/parsing_strategy.md` | documentation | lists ORCA under DFT outputs and LAMMPS under molecular dynamics; no implementation |

Function entry points in source (generic, not LAMMPS/ORCA-specific):

- `src/data_analysis/md_readers.py`: `list_md_readers()`, `md_reader_capabilities()`, `read_cp2k_energy_artifact()`, `iter_cp2k_xyz_frames()`, `iter_cp2k_xyz_artifact_frames()`.
- `src/data_analysis/dft_readers.py`: `list_dft_readers()`, `read_dft_file()` (registry-driven; no ORCA-specific branch).

Schemas: the `schemas/` directory contains 35 generic analysis schemas; **no LAMMPS- or ORCA-specific schema** was found. Slurm templates: **NOT_FOUND**; `slurm` appears only in tests/docs (`tests/test_pipeline_job_analysis_api.py`, `docs/DFT_REMEDIATION_PROGRESS.md`, `docs/DA_DEVELOPMENT_AND_CI_STATUS.md`, `docs/MD_POSTPROCESSING_ACCEPTANCE.md`).

Local reader dependency gap: `ase` 3.29.0 is installed; `cclib` and `MDAnalysis` are **NOT_AVAILABLE**. ORCA parsing through `cclib` therefore cannot run locally without an install; LAMMPS parsing through `ase` is possible in principle, through `MDAnalysis` is not.

### 5.2 `Beilong_HPC` (BSCC-A skill)

**LAMMPS/ORCA parser implementations: `NOT_FOUND`.**

- Slurm templates:
  - `.agents/skills/bscc-a-hpc-workflow/templates/slurm/bscc-a-smoke.slurm`
  - `.agents/skills/bscc-a-hpc-workflow/templates/slurm-privacy-header.sbatch`
- Schemas (generic HPC call contract, not LAMMPS/ORCA):
  - `schemas/pipeline-hpc-call-1.0.0.request.schema.json`
  - `schemas/pipeline-hpc-call-1.0.0.response.schema.json`
- LAMMPS/ORCA smoke artifacts (inputs and Slurm scripts only):
  - `tests/batch/software-batch-v2/lammps/in.lj`, `tests/batch/software-batch-v2/lammps/sub.sh`
  - `tests/batch/software-batch-v2/orca-5.0.1/h2.inp`, `tests/batch/software-batch-v2/orca-5.0.1/sub.sh`
  - `tests/software-smoke/lammps/`, `tests/software-smoke/orca/`
- Function entry points: `.agents/skills/bscc-a-hpc-workflow/scripts/bscc_a_interface.py` exposes the callable operations (`capabilities`, `preflight`, `validate_input`, `prepare`, `submit`, `status`, `reconcile`, `collect`); `bscc_a_job_record.py` and `bscc_a_resource_advisor.py` are supporting helpers. None is a LAMMPS/ORCA output parser.

### 5.3 `UCAS_hpc` (HPC skill)

**LAMMPS/ORCA parser implementations: `NOT_FOUND`.**

- Slurm templates:
  - `.agents/skills/hpc-remote-workflow/templates/slurm/cp2k-2025.2-openmpi.slurm`
  - `.agents/skills/hpc-remote-workflow/templates/slurm/gpu-capability-probe.slurm`
  - `tests/software-smoke/lammps/job.slurm`
  - `tests/software-smoke/orca/job.slurm`
- Schemas: **NOT_AVAILABLE** (the repository has no `schemas/` directory).
- Function/script entry points:
  - `scripts/software_module_inventory.sh` and `.agents/skills/hpc-remote-workflow/scripts/software_module_inventory.sh`: `probe_module lammps/22Jul2025 lmp_mpi lmp`; `probe_module orca/6.1.0 orca`.
  - `.agents/skills/hpc-remote-workflow/scripts/hpc_gpu_build_probe.sh`: `probe LAMMPS lammps/22Jul2025 lmp_mpi lammps`.
  - `.agents/skills/hpc-remote-workflow/scripts/hpc_job_diagnose.sh`: diagnosis marker regex includes `ORCA TERMINATED NORMALLY` and `Loop time of`.

### 5.4 Capability summary

| Capability | Data_analysis | Beilong_HPC | UCAS_hpc |
|---|---|---|---|
| ORCA output parser | PLANNED_ONLY (registry) | NOT_FOUND | NOT_FOUND |
| LAMMPS output parser | PLANNED_ONLY (registry) | NOT_FOUND | NOT_FOUND |
| ORCA-specific schema | NOT_FOUND | NOT_FOUND | NOT_AVAILABLE |
| LAMMPS-specific schema | NOT_FOUND | NOT_FOUND | NOT_AVAILABLE |
| Generic Slurm templates | NOT_FOUND | AVAILABLE | AVAILABLE |
| LAMMPS/ORCA module probe | NOT_FOUND | NOT_FOUND | AVAILABLE |

## 6. Version-compatibility risk

- **ORCA:** local `5.0.4` (MS-MPI build) vs UCAS-HPC `6.1.0` vs BSCC-A `5.0.1`. ORCA 5.x and 6.x differ in keywords and output formatting; any parser or input template must declare the target major version rather than assume compatibility.
- **LAMMPS:** local `4Jul2026` (serial MPI STUBS, many packages) vs UCAS-HPC `22Jul2025` (module `lmp_mpi`) vs BSCC-A `VERSION_NOT_RECORDED`. Force-field availability and package sets can differ between these builds.
- Local ORCA is not on `PATH`; local LAMMPS is serial-only; neither should be assumed to match HPC behavior.

## 7. Limitations and non-actions

- No ORCA calculation was executed; the local ORCA version is evidenced by distribution artifacts, not a runtime banner.
- Multiwfn was not launched (GUI); its version is the installation label plus manuals.
- HPC checks are based on checked-in evidence from the local HPC repositories. No live SSH probe was performed in this audit; HPC statuses are `AVAILABLE_DOCUMENTED`, not freshly verified.
- No Slurm job was submitted, no compute task was run, and no remote file was changed.
- No source, configuration or test file in `Computation--pipeline`, `Data_analysis`, `Beilong_HPC` or `UCAS_hpc` was modified.
- The expected `Computation--pipeline` baseline `b834b735` could not be audited because it is absent from every local object database; the current local HEAD `43a10098` was used instead.

## 8. Verdict

| Area | Verdict |
|---|---|
| Local ORCA 5.0.4 + MS-MPI + `orca_2mkl` | PASS (presence and version evidence) |
| Local Multiwfn 3.8 dev | PASS (presence; GUI not launched) |
| Local LAMMPS 4Jul2026 | PASS with constraint: serial (MPI STUBS), `ML-MACE` absent |
| HPC ORCA/LAMMPS | AVAILABLE_DOCUMENTED (not live-probed) |
| Upstream LAMMPS/ORCA parsers | NOT_FOUND (registry placeholders only) |
| `Computation--pipeline` baseline | BASELINE_MISMATCH (`b834b735` absent, HEAD `43a10098`) |

Overall: **AUDIT_COMPLETE_WITH_GAPS** - local tooling is usable, HPC capability is documented, upstream parser implementation is still missing, and the expected pipeline baseline could not be verified.
