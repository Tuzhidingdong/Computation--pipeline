# Dual HPC Login-Node Read-Only Probe: ORCA and LAMMPS

- **Date:** 2026-12-12
- **Mode:** tester-only, read-only login-node probe
- **QA branch:** `qa/local-dual-hpc-orca-lammps-probe-20261212`
- **QA branch base:** `Computation--pipeline` `origin/main` = `ea17b952358ed43c516cb3b48f6530603ce4b960` (includes PR #402)
- **Path policy:** remote installation roots are replaced by `<MODULE_ROOT>`; only the relative module structure is retained. No account names, credentials, login-node host names or private home paths are reproduced.

## 1. Scope and method

- Connected through the existing isolated SSH aliases (`hpc` for UCAS-HPC, `bscc-a` with the dedicated BSCC-A config).
- Ran only module discovery, module loads, `command -v`, `orca -v`, `mpirun --version` and `lmp -h`.
- **No scientific calculation was run. No Slurm job was submitted. No source file was modified.**
- `lmp -h` and `orca -v` are capability/version probes, not calculations.
- Module inventories are timestamped observations and may change on the clusters.

## 2. UCAS-HPC login node

### 2.1 Available modules (exact names)

| Family | Modules |
|---|---|
| ORCA | `orca/6.1.0` |
| LAMMPS | `lammps/22Jul2025` |
| OpenMPI | `openmpi/4.1.8`, `openmpi/5.0.9` |
| Intel MPI | `intelmpi/2019` |

### 2.2 ORCA (recommended `orca/6.1.0`)

| Field | Result |
|---|---|
| Module | `orca/6.1.0` |
| Auto-loaded MPI | `openmpi/4.1.8` |
| `which orca` (sanitized) | `<MODULE_ROOT>/orca-6.1.0/orca` |
| Version | **ORCA 6.1.0** (`Program Version 6.1.0  -  RELEASE   -`) |
| `mpirun --version` | **Open MPI 4.1.8** |
| `orca_2mkl` | **AVAILABLE**: `<MODULE_ROOT>/orca-6.1.0/orca_2mkl` |

### 2.3 LAMMPS (recommended `lammps/22Jul2025`)

| Field | Result |
|---|---|
| Module | `lammps/22Jul2025` |
| Executable | **`lmp_mpi`** (no `lmp` on PATH) |
| Path (sanitized) | `<MODULE_ROOT>/lammps-22Jul2025/bin/lmp_mpi` |
| Version header | **`22 Jul 2025`** |
| Module dependencies | `tbb/2022.2`, `compiler-rt/2025.2.0`, `umf/0.11.0`, `compiler/2025.2.0`, `mkl/2025.2`, `mpi/2021.16` (Intel MPI) |

Installed packages:

```text
AMOEBA ASPHERE BOCS BODY BPM BROWNIAN CG-DNA CG-SPICA CLASS2 COLLOID COLVARS
COMPRESS CORESHELL DIELECTRIC DIFFRACTION DIPOLE DPD-BASIC DPD-MESO DPD-REACT
DPD-SMOOTH DRUDE EFF ELECTRODE EXTRA-COMMAND EXTRA-COMPUTE EXTRA-DUMP
EXTRA-FIX EXTRA-MOLECULE EXTRA-PAIR FEP GRANULAR INTERLAYER KSPACE LEPTON
MACHDYN MANYBODY MC MEAM MESONT MISC ML-IAP ML-POD ML-SNAP ML-UF3 MOFFF
MOLECULE OPENMP OPT ORIENT PERI PHONON PLUGIN POEMS QEQ REACTION REAXFF
REPLICA RHEO RIGID SHOCK SPH SPIN SRD TALLY UEF VORONOI YAFF
```

| Package check | Status |
|---|---|
| `MANYBODY` | AVAILABLE |
| `REAXFF` | AVAILABLE |
| `MOLECULE` | AVAILABLE |
| `KSPACE` | AVAILABLE |
| `EXTRA-PAIR` | AVAILABLE |
| `ML-IAP` | AVAILABLE |
| `ML-MACE` | **NOT_AVAILABLE** |

## 3. BSCC-A login node

### 3.1 Available modules

ORCA modules:

```text
orca/4.2.0-thc  orca/4.2.1-cjj  orca/5.0.1
```

LAMMPS modules (25 exact names):

```text
lammps/20Sep2021
lammps/openmpi/7Aug19-g++-Leicc
lammps/intel-20/3Mar20-chenh
lammps/wc/22Aug18-omp-KOKKOS1
lammps/intel17/2Jun2020-jpg-yangzq
lammps/intel17/3Mar20-thc
lammps/intel17/7Aug19-ls-QUIP
lammps/intel17/11Aug2017-ips17
lammps/intel17/22Aug18-fenggl
lammps/intel17/22Aug18-GRANULAR
lammps/intel17/22Aug18-omp-KOKKOS
lammps/intel17/27May2021-basic-avx256
lammps/intel17/29Sep2021-ips17-plumed2.8.0
lammps/intel17/30Jul2021-kim_api+n2p2+voro
lammps/intel17/lammps-19Jul19-full
lammps/intel17/lammps-20Sep2021-ly
lammps/intel18/3Mar20-zyq
lammps/intel18/7Aug19-lmp
lammps/intel18/20Sep2021
lammps/intel18/22Aug18-zyq
lammps/intel19/7Aug19-thc
lammps/intel19/12Dec18-Leicc
lammps/intel20/3Mar20-ips20+lammps-conp
lammps/intel20/stable_16Mar2018
lammps/oneAPI.2022.1/29Oct2020-no_lib
```

MPI modules: the full inventory is recorded in `evidence.json` (`mpi_modules_available`). It includes OpenMPI and Intel MPI stacks plus MPICH/MVAPICH2. The ORCA module uses **`mpi/openmpi/4.1.1`**.

### 3.2 ORCA (recommended `orca/5.0.1`)

| Field | Result |
|---|---|
| Module | `orca/5.0.1` |
| MPI dependency | `mpi/openmpi/4.1.1` |
| `which orca` (sanitized) | `<MODULE_ROOT>/orca/orca_5_0_1_linux_x86-64_shared_openmpi411/orca` |
| Version | **ORCA 5.0.1** (`Program Version 5.0.1 -  RELEASE  -`) |
| `mpirun --version` | **Open MPI 4.1.1** |
| `orca_2mkl` | **AVAILABLE** in the same ORCA 5.0.1 tree |
| ORCA 6.x | **NOT_AVAILABLE** (only 4.2.x and 5.0.1 modules exist) |

### 3.3 LAMMPS (fills the previous `VERSION_NOT_RECORDED`)

Selection rule: follow the historical smoke-test order (`module -t avail lammps`, reverse version sort), load candidates until one exposes a recognized executable. Newer candidates either failed to load or exposed no executable:

- `lammps/20Sep2021`: **LOAD_FAIL** (missing dependency `mpi/intel/18.0.2-thc-public4`).
- `lammps/intel17/29Sep2021-ips17-plumed2.8.0`: loads, but **no recognized `lmp`/`lmp_mpi` executable**.
- First loadable module with an executable: **`lammps/openmpi/7Aug19-g++-Leicc`**.

| Field | Result |
|---|---|
| Module | `lammps/openmpi/7Aug19-g++-Leicc` |
| Executable | **`lmp_mpi`** |
| Path (sanitized) | `<MODULE_ROOT>/lammps/openmpi/7Aug19-g++/bin/lmp_mpi` |
| Version header | **`7 Aug 2019`** (previously `VERSION_NOT_RECORDED`) |
| MPI family | OpenMPI module; exact `mpirun` version not established (`mpirun --version` was rejected by this environment) |

Installed packages:

```text
ASPHERE BODY CLASS2 COLLOID CORESHELL DIPOLE GRANULAR KSPACE MANYBODY MC MISC
MOLECULE OPT PERI QEQ REPLICA RIGID SHOCK SNAP SPIN SRD USER-BOCS USER-CGDNA
USER-CGSDK USER-DIFFRACTION USER-DPD USER-DRUDE USER-EFF USER-FEP USER-INTEL
USER-MANIFOLD USER-MEAMC USER-MESO USER-MGPT USER-MISC USER-MOFFF USER-OMP
USER-PHONON USER-PTM USER-QTB USER-REAXC USER-SMTBQ USER-SDPD USER-SPH
USER-TALLY USER-UEF USER-YAFF
```

| Package check | Status |
|---|---|
| `MANYBODY` | AVAILABLE |
| `REAXFF` | **NOT_AVAILABLE** as modern `REAXFF`; legacy `USER-REAXC` is present |
| `MOLECULE` | AVAILABLE |
| `KSPACE` | AVAILABLE |
| `EXTRA-PAIR` | **NOT_AVAILABLE** |
| `ML-IAP` | **NOT_AVAILABLE** |
| `ML-MACE` | **NOT_AVAILABLE** |

## 4. Baseline synchronization and ORCA backtest

### 4.1 QA acceptance branch

`qa/local-orca-lammps-mvp-acceptance-20261211` is present on `origin` at `d4c37e78ec4534dbe86d4044a5018679a1605713` (push confirmed; `Everything up-to-date`).

### 4.2 `main` timeline observed in this task

| Point | `origin/main` |
|---|---|
| Initial check | `aaa3c8ba` (PR #401 merged; PR #402 not yet merged) |
| After PR #402 merged | **`ea17b952`** (`fix(orca): prevent citation banner from misclassifying SP (#402)`) |

### 4.3 Saved-output backtest (no ORCA rerun)

Reused the saved real ORCA 5.0.4 H2 stdout (`h2.out`, 34,865 bytes). ORCA was **not** executed again.

| Code under test | Natural inference | Section |
|---|---|---|
| `aaa3c8ba` (pre-fix) | `COMPLETED_NOT_CONVERGED` | `OPTIMIZATION` (wrong) |
| **`ea17b952` (post-fix)** | **`COMPLETED_CONVERGED`** | **`STATIC_SINGLE_POINT`** |

Post-fix fields: version `5.0.4`, dialect `orca_5`, `completion_marker_seen=true`, `scf_converged=true`, total energy `-1.166872638159` hartree (`MEASURED`).

**Backtest verdict: PASS.**

## 5. Summary

| Probe | Verdict |
|---|---|
| UCAS-HPC ORCA 6.1.0 + OpenMPI 4.1.8 + `orca_2mkl` | PASS |
| UCAS-HPC LAMMPS 22Jul2025 (`lmp_mpi`) | PASS; `ML-MACE` absent |
| BSCC-A ORCA 5.0.1 + OpenMPI 4.1.1 + `orca_2mkl` | PASS |
| BSCC-A LAMMPS 7 Aug 2019 (`lmp_mpi`) | PASS; old build, no `ML-IAP`/`ML-MACE`/`EXTRA-PAIR`, legacy `USER-REAXC` |
| QA acceptance branch on origin | PASS (`d4c37e78`) |
| ORCA natural-inference backtest after PR #402 | PASS |

## 6. Limitations

- Login-node observations only; no compute-node or scheduler validation.
- No calculation was executed, so this is a software-availability probe, not a scientific smoke test.
- Module sets can change without notice; the recorded SHAs and module names are the evidence.
- BSCC-A LAMMPS is a 2019 build and is not equivalent to the local 4 Jul 2026 build or UCAS-HPC 22 Jul 2025 build.
- No private paths, account names, host names or credentials are included in this report.
