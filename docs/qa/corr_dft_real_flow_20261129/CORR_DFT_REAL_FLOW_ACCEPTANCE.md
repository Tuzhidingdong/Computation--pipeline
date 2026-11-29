# CORR DFT Pipeline — Local Real-Flow Acceptance (2026-11-29 round)

Status: **BLOCKED — real Data_analysis API runbook did not pass; real structures NOT_FOUND; candidate inputs NOT_RUN**

This is a tester-only round. No Pipeline/chem-scitoolkit production code was modified.
No HPC/SSH access, Slurm submission, CP2K execution, model approval, CalculationPlan
freeze, or PR/branch modification was performed.

## 1. Scope and method

1. Re-verified the authoritative source baselines before running anything.
2. Executed the Agent B Windows acceptance runbook
   `docs/qa/LITERATURE_ACQUISITION_WINDOWS_ACCEPTANCE_RUNBOOK.md` from a clean clone of
   PR #9 head `885df9eee2d3233b99de807474bdf190afafd05c`, against the pinned local
   Data_analysis PR #11 checkout at `489ac0da2999e002add50d8181d8cb92274c7d05`
   (`<WORKSPACE>\outputs\pipeline_pr9_artifact_chain_20261128\data_analysis`).
3. Performed a read-only inventory of real Cu-20 / SnCu-20 structures and Artifact IDs.
4. Verified the `chem-scitoolkit` finite-cluster input builder and validator toolchain.
5. Generated **no** candidate `.inp` because the mandatory real inputs do not exist.

All commands, stdout/stderr, and machine-readable results are preserved in
`<WORKSPACE>\outputs\corr_real_flow_20261128\reports\`.

## 2. Baseline verification (unchanged)

| Item | SHA-256 / HEAD | Expected | Result |
|---|---|---|---|
| Pipeline workspace HEAD | `5e6e26fdf94efbac54182f819f4879c1aafb1d4d` | same | PASS, clean |
| PR #9 checkout HEAD | `885df9eee2d3233b99de807474bdf190afafd05c` | same | PASS, clean |
| Data_analysis PR #11 checkout HEAD | `489ac0da2999e002add50d8181d8cb92274c7d05` | same | PASS, clean |
| PR #10 remote head | `097dedba00f3f6c562ca8df57ca06ff639a3794f` | same | PASS |
| Frozen DOCX | `eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6` | same | PASS |
| Original Manifest | `89cc15f4e1dcebc5bb336073b509d0fb0cd1eecb91368b2089d956c472d896fa` | same | PASS |
| Resolved WP1 Manifest | `b0b0ee8da94f54eb9b1dfd9179fe5d7c34a40742a08537f66ec2f980195f183c` | same | PASS |
| Project Profile | `c4f069ba50d1629d16da8322f976347fd46c154bc3fca541471994b509e6cd96` | same | PASS |

No original DOCX, Manifest, Profile, Project Run, PR branch, PR, or `main` was touched.

## 3. Agent B runbook execution — real Data_analysis PR #11 API

Runbook section 5 command, with `PIPELINE_DATA_ANALYSIS_SOURCE_ROOT` set to the pinned
Data_analysis checkout and cleared afterwards:

```
python -m pytest -q tests/integration/test_data_analysis_pr11_artifact_chain.py
```

| Job | Command | Result |
|---|---|---|
| Real API chain | `test_data_analysis_pr11_artifact_chain.py` | **FAIL** — `1 failed`, exit 1 |
| Data_analysis factory (offline) | `test_data_analysis_factory.py` | PASS — `2 passed` |
| Literature acquisition (offline) | `test_literature_acquisition.py` | FAIL — `8 failed, 18 passed` (Windows path-length regression) |
| Preprocessing (offline) | `test_source_preprocessor.py`, `test_preprocessing_pipeline.py` | PASS — `4 passed` |

### 3.1 Real-API failure (exact)

`tests/integration/test_data_analysis_pr11_artifact_chain.py:206`:

```
dossier_body = {
    "schema_version": "1.0", "dossier_id": "synthetic-dossier",
    "literature_evidence_packages": [{
        "package_id": package_ref["package_id"], ...
    }],
}
E   KeyError: 'package_id'
```

The test reached `persist_literature_evidence_package(...)` successfully: the package was
built, schema-validated, registered (`package_ref["status"] == "REGISTERED"`), its SHA-256
was verified against `resolved_path`, and its parent Artifact IDs were checked. It fails
only because `persist_literature_evidence_package()` returns `canonical_sha256` but no
`package_id` key (source:
`pipeline_contracts/literature_acquisition/literature_evidence.py`, registration return
path). This is the identical failure recorded in the PR #9 acceptance round; no fix was
applied because this role is tester-only.

**Conclusion:** the Data_analysis API runbook is **not** a full PASS. It is not a SKIP
either — the real API was exercised and failed at the evidence-package reference step.
Any claim of real Data_analysis PR #11 API acceptance is therefore **not supported** in
this round.

### 3.2 Offline regression note

The 8 literature-acquisition failures are dominated by Windows path-length errors
(`FileNotFoundError: [WinError 3]` / `WinError 206`) inside deeply nested pytest temporary
directories (for example
`...\test_source_package_main_only_0\packages\.10.1000_main-only-...\staging\processed\10.1000_main-only\01_preprocessing\source_si_unpacked`).
At least one failure (`test_source_package_registration_e2e_marks_mock_artifacts_and_links_evidence`)
instead reports acquisition status `UNAVAILABLE` (no authorized Cookie available) rather
than `COMPLETE`. These are environment/authorization regressions, consistent with the
prior PR #9 round, and are not evidence of a Data_analysis API failure. They are
nevertheless real failures and are reported as such. No Cookie was read or logged
(`cookie_contents_logged: false`, `cookie_contents_artifacted: false`).

Full logs: `01_real_api_stdout.txt`, `01_real_api_stderr.txt`, `02_da_factory_stdout.txt`,
`03_literature_stdout.txt`, `04_preprocessing_stdout.txt`, `runbook_results.json`.

## 4. Real Cu-20 / SnCu-20 structure inventory — NOT_FOUND

Read-only search covered `<WORKSPACE>\hyy`, `<WORKSPACE>\outputs` (including
all QA synthetic projects and previous Project Runs), and
`<WORKSPACE>\Computation--pipeline` (including all local preflight checkouts).

| Check | Result |
|---|---|
| Structure files (`*.xyz`, `*.cif`, `POSCAR`, `CONTCAR`, `*.traj`, `*.vasp`, `*.pdb`, `*.cell`, `*.mol`, `*.sdf`) | 6 total — all are `cp2k-output-tools` test fixtures (`minimal.xyz`, `one_restart.xyz`, `restart_before_first.xyz`), none is a catalyst structure |
| Files named `Cu20` / `SnCu` / cluster / structure / geometry | 0 real structure files; only source code, reports, and prior inventory documents |
| Registry Artifact JSON records mentioning Cu20/SnCu/Sn-q14/cluster | 0 of 10 registry directories |
| Content matches for `Cu20`/`SnCu20` in plan/manifest/reports | Narrative/plan text only (e.g. "Cu-20 48 atoms / 280 electrons; SnCu-20 51 atoms / 306 electrons") — no file path, SHA-256, or Artifact ID |
| Authoritative plan note | `plan_parameters.json` itself states: `No structure file (xyz/cif/pos) exists under <WORKSPACE>\hyy` |
| Real Data_analysis project root with a real structure Artifact | NOT_FOUND (only QA synthetic project `synthetic_project_01` and the real DOCX acceptance project, neither contains a catalyst structure) |

Therefore: **no real structure file, no Artifact ID, and no Artifact SHA-256** is available
for either Cu-20 or SnCu-20. No owner-supplied Artifact ID exists either. The public
Data_analysis API cannot resolve an Artifact by path/SHA alone, so this cannot be
recovered locally.

## 5. Toolchain verification

| Component | Result |
|---|---|
| `chem-scitoolkit` checkout | `<WORKSPACE>\Computation--pipeline\.pipeline\local_preflight\upstream_sources\chem-scitoolkit`, branch `dft-finite-cluster-production-interfaces`, HEAD `dc1290a6c58aa9291b1b5d28503ac9a95ffbc4ba`, clean — exactly the pinned commit |
| Builder import | `my_sci_toolkit.simulation.cp2k.builder.CP2KInputBuilder.build_finite_system` — **PASS**, importable and signature verified (`atoms`, `cell`, `kind_definitions`, charge/spin, cell/poisson periodicity, functional, dispersion, cutoffs, SCF options) |
| ASE | `3.29.0` — available |
| pymatgen | **NOT available** in the default interpreter (`ModuleNotFoundError`) |
| `cp2klint` | Executable present at `...\pint0262_candidate_20261127\site\bin\cp2klint.exe`; fails with `ModuleNotFoundError: cp2k_input_tools` unless `PYTHONPATH` points to `...\pint0262_candidate_20261127\site`; with that `PYTHONPATH`, `--help` exits 0 (only a NumPy/SciPy version warning). Evidence: `05_cp2klint_help_stdout.txt` |

No candidate input was generated, so no `cp2klint` input validation was run.

## 6. Candidate CP2K input generation — NOT_RUN

`build_finite_system()` is available and importable, but the gating inputs are absent:

| Required input | Status |
|---|---|
| Real Cu-20 and SnCu-20 structure (coordinates + cell) | **MISSING** |
| Real Artifact ID and SHA-256 for each structure | **MISSING** |
| Authoritative charge / multiplicity / UKS per candidate from a complete CalculationPlan | **MISSING** (no CalculationPlan exists; model approval pending) |
| Sn-q14 basis and potential (both `BASIS_MOLOPT` and `GTH_POTENTIALS`) | **MISSING** locally; only Sn q4 present |
| Complete runtime/HPC backend and resources | **MISSING** (no `runtime.local.json`; no backend selected) |

Result: **`NOT_RUN`**. No synthetic structure, no guessed basis/potential, no Sn-q4
substitution, and no fake Artifact/CP2K result was created. Nothing was submitted or run.

## 7. Overall acceptance decision

| Criterion | Result |
|---|---|
| Real Data_analysis PR #11 API runbook full PASS | **NO** — real-API test FAIL (`KeyError: 'package_id'`) |
| Real structures located | **NO** — NOT_FOUND |
| Candidate inputs generated and cp2klint-validated | **NO** — NOT_RUN (no real inputs) |
| Freeze / approve / submit / execute | **NOT PERFORMED** (not authorized) |

**Decision: BLOCKED.** Real-flow acceptance cannot proceed. The blocking items are
owned by the Pipeline/Data_analysis maintainers and the project owner, not by this
tester role:

1. Fix `persist_literature_evidence_package()` to return `package_id` in the evidence
   package reference, then re-run the Agent B runbook to obtain a full PASS.
2. Provide the real Cu-20 / SnCu-20 structure Artifact IDs and SHAs (or import them into
   a real Data_analysis project so they can be registered).
3. Provide the frozen CalculationPlan with authoritative spin/charge/UKS parameters and
   the Sn-q14 basis/potential files.
4. Add `project start-resolved` in PR #10 (currently absent at
   `097dedba00f3f6c562ca8df57ca06ff639a3794f`) so the resolved Manifest can create a
   Project Run through the official CLI.

No HPC connection, SSH, queue query, Slurm job, or CP2K process was initiated at any point.

