# CP2K DFT profile upstream source audit — 2026-11-29

## Scope and reuse decision

This audit pins the upstream release/source bytes used to seed the first Pipeline-owned profile data. It deliberately distinguishes a reusable software configuration from a project-approved scientific method. No CP2K production input, electronic state, geometry, charge, spin, cutoff convergence, or production applicability is inferred from upstream sample values.

| Upstream | Pinned revision / source | License | Inspection result | Reuse decision |
|---|---|---|---|---|
| atomate2 | tag `v0.1.7` (tag commit `eeacb2ca22e8dd8f549ef537fce5865a96eeb402`); `BaseCp2kSet.yaml` Git blob `cc29d3aaf4faf35ea49a54254288c20e1edc5664` (SHA-256 `ede6a91346fbe9014dadbd1343f03aa30aefcbf3e187d4772aa2cc42e46b494c`); `base.py` blob `a63121c55bc8df3c6c2b734a4e282fc372b648ba` (SHA-256 `7b28a6d6ca494fd373f40854ca9ed224295a3f14d5bece31aae49ab8f5208133`); tests `test_base.py` blob `05fe0a8953aa973257adff8029bc8433e07e1854`, `test_core.py` blob `48a5de33a3d036a2b7dc064689d8531742d47f4c`, `conftest.py` blob `45661d6ad4da22d3da17d911fb191befe96c10fb` | BSD-3-Clause-LBNL (project metadata; exact LBNL license text pinned; SHA-256 `3763f8ed8e1075a8a100984d0e25cc55d42a47f30af65119afa53546dc4a4ee0`) | Generator, configuration, test fixtures and package metadata inspected | Migrate factual resource IDs and reference settings only; no Python code copied. Upstream CP2K tests use mocked CP2K execution/reference outputs; they do not establish real runtime or convergence. Full LICENSE reproduced in `docs/third_party/ATOMATE2_NOTICE.md`. |
| pymatgen | API documentation `pymatgen.io.cp2k` (docs build 2026.10.16); source docs identify `DftSet`, `RelaxSet`, `StaticSet`, `CellOptSet`, basis/potential helpers and Structure/Molecule inputs; exact implementation source could not be pinned through checked GitHub file API | MIT | API docs reviewed; documented `CP2K_VERSION='v2022.1'`; DftSet signature has `multiplicity=0`, `ot=True`, `eps_scf=1e-6`, `max_scf=None`, `cutoff=None`, `rel_cutoff=50`, optional kpoints, `smearing=False` | Adapt input-set/override and per-element basis-potential mapping concepts only. Constructor defaults are not project science decisions and no pymatgen defaults are copied. No exact source commit or implementation tests claimed. |
| AiiDA CP2K | main commit `f66bd3cf45577375a11d971d6fb239a5a4b6fac6`; CalcJob source `calculations/__init__.py` blob `56f51dc5f4c4d38e4d46386f9249a8573074c1e4`; parser `parsers/__init__.py` blob `b4acf40080d759e67aba0ab7ec0e7f411847af3e`; output parsing `utils/parser.py` blob `3698fd35cd63ab2b893057fd288e3090d3e69aba`; `pyproject.toml` blob `bc8ee3f379eff477b88ec8b43cd388bdf0b30115` | MIT (`LICENSE.txt` blob `23aa44637dacf1428663337fa2d958b87d47ef5e`) | CalcJob, parser, output parser and plugin entry points inspected | Reuse only the separation of input data namespaces/validators, calculation execution record, parser exit conditions and output parsing provenance. No AiiDA dependency or workflow infrastructure added. |
| CP2K official manual | Basis sets, pseudopotentials, DFT method and CUTOFF/REL_CUTOFF documentation | CP2K manual terms | Technical guidance reviewed; documentation examples are not system-specific convergence results | Use as authoritative decision/reference links; no universal numerical defaults copied. |

## pymatgen API observations (not migrated as parameter defaults)

The pymatgen CP2K set documentation describes a generic input-set hierarchy with per-element `basis_and_potential`, `element_defaults`, `DftSet` plus task subclasses, and explicit `override_default_params`. It accepts either a `Structure` or `Molecule`. The documentation notes that OT should be used with a band gap, smearing is intended for small/no-gap systems, and `REL_CUTOFF` is meaningful only relative to an adequate `CUTOFF`. It also explicitly says the set is a work in progress. The docs' CP2K version constant is `v2022.1`; it is not proof of compatibility with the installed executable.

The docs' defaults (`multiplicity=0`, `ot=True`, `eps_scf=1e-6`, `rel_cutoff=50`, `cutoff=None`, `max_scf=None`, optional k-points and disabled smearing) are package interface defaults, not a complete method selection. In particular, multiplicity, spin, cell/boundary conditions, XC/dispersion, numeric cutoff and convergence are never silently taken from them. No pymatgen value was copied into the executable profile candidates because we did not obtain a pinned source commit plus tested source implementation in this change.

Documentation reviewed: https://pymatgen.org/pymatgen.io.cp2k.html (2026.10.16 documentation build).

## Upstream test and execution-boundary findings

The atomate2 v0.1.7 tests establish configuration/input-generation behavior, not real DFT correctness:
- `test_base.py` checks that stored CP2K input directories parse as valid and that recursive nested updates merge predictably.
- `test_core.py` checks generated task sections such as `ENERGY_FORCE`, `GEO_OPT`, `CELL_OPT`, k-point presence, and selected hybrid/PDOS sections.
- `conftest.py` defines a Si fixture with `DZVP-MOLOPT-SR-GTH` and `GTH-PBE-q4`, and monkeypatches Pymatgen settings to PBE/DZVP-MOLOPT/pFIT. Its `mock_cp2k` replaces CP2K execution by copying checked-in reference inputs/outputs. These tests are useful for API/configuration behavior only; they cannot validate a real executable, remote data files or convergence.
- The v0.1.7 package metadata requires Python `>=3.12` and declares `BSD-3-Clause-LBNL`. Pipeline 001 copies no atomate2 dependency and does not inherit this runtime requirement.

AiiDA CP2K's `Cp2kCalculation(CalcJob)` exposes separate `basissets` and `pseudos` input namespaces guarded by validators; its parser distinguishes missing/incomplete/ABORT/SCF-not-converged/walltime conditions and emits parsed output structures/parameters. The package entry points register CalcJob, parsers and a workchain, and require Python `>=3.10` with AiiDA Core `>=2.7,<3`. This supports the pattern of explicit inputs plus separate execution and parse records, but we do not add AiiDA to this pipeline.

## atomate2 values actually extracted

From `BaseCp2kSet.yaml`:
- `KPOINTS.reciprocal_density = 64`.
- `algorithm = IRAC`.
- `basis_filenames = [BASIS_ADMM_UZH, BASIS_MOLOPT_UZH]`.
- `potential_filename = POTENTIAL_UZH`.
- `cutoff = 0`, explicitly interpreted upstream as AUTO; it is **not** migrated as a numeric CUTOFF.
- `eps_scf = 1e-6`, `ot = true`, `preconditioner = FULL_SINGLE_INVERSE`, `minimizer = DIIS`, `ngrids = 5`, `rel_cutoff = 50`, `smearing = true`.
- `max_iter = 100` remains upstream metadata; it is **not** re-labelled CP2K `MAX_SCF`.
- The YAML has 118 element entries with package resource IDs. These are not CP2K KIND selectors, exact basis names, pseudopotential valence counts or evidence of XC compatibility.
- Cu, Sn and O selector IDs are recorded in the versioned library data. Their presence does not change the scientific composition of any project model.

The base set does not specify its XC functional or dispersion choice. Its reciprocal-density k-point policy, smearing flag and OT/IRAC settings are periodic-materials workflow context; they are not transplanted into molecule, finite-cluster, supported-cluster or slab tasks. The values remain `REFERENCE_ONLY`.

From `base.py`:
- `Cp2kInputGenerator` exposes `user_input_settings`, `config_dict`, structure/task updates and a deterministic override stage.
- The generator accepts `Structure | Molecule` and can expose basis/potential data files from the generated input set.
- This establishes interface capability and a reusable configuration pattern, not a validated finite supported-catalyst DFT profile.

## Pipeline integration boundary retained

Pipeline 001 owns the profile catalog lookup, family/task selection, approval decision and provenance handoff. The current MethodPlanner remains the sole source-precedence resolver and still applies no scientific defaults. The existing MethodPlan → CalculationPlan path is retained. Pipeline 002's pinned `chem-scitoolkit` CP2KInputBuilder commit `fcdb0405b0336a50bab46947039a700505a2a00a` and its validator remain the only input rendering/linting implementation. Pipeline 003's existing Data_analysis registration remains the sole Artifact registration path. This change adds no new renderer, Artifact registry, CalculationPlan schema or workflow runtime.

## Profile coverage and limits

- **Periodic bulk:** one atomate2-derived `REFERENCE_ONLY` profile. Numeric CUTOFF is absent; XC/dispersion and several execution fields remain absent; actual BASIS/POTENTIAL file contents, KIND selector expansion, valence, compatibility and convergence are not validated.
- **Isolated molecule / finite cluster:** generator capability reference only, with no numerical method values.
- **Slab/surface and finite supported cluster:** no validated profile. Exact surface/slab boundary policy or finite supported-cluster Poisson/KIND/science settings must be established from the actual approved structure and project evidence.
- Task entries for `cp2k.geo_opt` and `cp2k.energy` are operation mappings only; they add no scientific parameter defaults.

## Non-goals and required later evidence

This change performs no local CP2K runtime inspection, no remote module/data-file inspection, no cutoff/basis convergence calculation, no real DFT execution, no HPC submission and no project profile approval. Before a profile can be promoted to `VALIDATED_FOR_SCOPE`, it needs exact CP2K executable and data-file hashes, verified per-element KIND and basis/potential/XC mapping (including valence where available), actual target-family validation and bounded numerical convergence evidence for the target property.
