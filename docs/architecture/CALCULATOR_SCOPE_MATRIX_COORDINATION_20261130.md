# Calculator applicability audit for transition-metal coordination workflows

**Review date:** 2026-11-30  
**Repository base:** `integration/manifest-prepared-input-handoff-20261130`  
**Audited base commit:** `8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c`  
**Scope:** source-backed applicability decision only. No calculation jobs, experiments, provider implementation changes or protocol changes were made.

## 1. Decision

The short answer is:

- **Exploratory geometry search: conditional GO.** The strongest immediate low-cost candidate is **spGFN2-xTB**, not ordinary GFN2-xTB. **MACE-POLAR-1** and **MACE-OMOL-0** are higher-priority machine-learning candidates to evaluate because their documented architectures condition on total charge and spin and their OMol25 domain includes Cu and Sn. None is verified for the project's Cu/Sn supported-cluster chemistry.
- **Local optimization: conditional GO for pre-optimization only.** Keep the atom graph, coordination topology, total charge and multiplicity fixed. Require matched CP2K geometry/force comparisons before using a candidate optimizer as anything more than a proposal generator. Do not accept a structure based on the surrogate's convergence flag alone.
- **Physical energy ranking: NO-GO for the MACE/xTB candidates today.** There is no retrieved Cu/Sn supported-cluster validation of relative energies and spin-state ordering compatible with the project's reference protocol. The existing owner-approved **CP2K PBE-D3(BJ), non-periodic MT** path remains the physical reference path. Its code-level integration is present, but the repository explicitly says live cluster execution and real calculations have not been verified.

**Most important distinction:** element coverage + ASE energy/force API is necessary but not sufficient. A provider must also have target-domain evidence, correct charge/spin semantics, force validation and reference-comparable relative energies.

## 2. The actual target domain

The audited project profile describes two finite, non-periodic supported-cluster systems:

| Project model | Elements | Atom count | Charge | Project multiplicity candidates |
|---|---|---:|---:|---|
| Cu-20 | Cu, C, H, O | 83 | 0 | 2, 4, 6 |
| SnCu-20 | Cu, Sn, C, H, O | 84 | 0 | 1, 3; conditional 5 |

The recorded project reference method is CP2K Quickstep/GPW, PBE-D3(BJ), non-periodic MT Poisson solver, 30/34 Å finite-system box sizes, 500/60 Ry CUTOFF/REL_CUTOFF, spin-polarized calculation and a 0.01 eV/Å force threshold. These are transcribed from `projects/corr_dft_v4_1/project_profile.json`; they are not reselected by this audit.

This domain is not equivalent to bulk Cu/Sn crystals or neutral organic molecules. It requires metal–oxygen donor bonds, supported-cluster electrostatics, explicit coordination topology, and multiple candidate spin multiplicities. A model trained on some metal-containing molecules may be a useful candidate, but it is not thereby a validated model for this supported Cu/Sn environment.

## 3. Capability decisions

| Capability | Decision now | Allowed use | Not allowed |
|---|---|---|---|
| Geometry search | **CONDITIONAL GO — exploratory only** | Propose alternative geometries/conformers at fixed explicit topology, charge and state. Prioritize spGFN2-xTB; evaluate MACE-POLAR-1 / MACE-OMOL-0 against the same references. | Automatically accepting a geometry, inferring donor atoms, oxidation state or spin state, or claiming verified Cu/Sn transferability. |
| Local optimization | **CONDITIONAL GO — pre-optimization only** | Relax a fully specified topology at one fixed charge/multiplicity; then compare against CP2K geometry and force evidence. | Allowing the optimizer to silently change coordination/connectivity or treating its convergence as chemical validation. |
| Physical energy ranking | **NO-GO for MACE/xTB** | Use the existing approved CP2K method as the physical reference, with explicit spin state and consistent energy cycles. | Ranking spin states with ordinary GFN1/GFN2; ranking Cu/Sn structures from unvalidated surrogate totals; comparing raw energies across model heads or to CP2K. |

This audit therefore does **not** designate a non-CP2K provider as `VERIFIED`.

## 4. Candidate comparison

### 4.1 xTB family

| Candidate | Cu / Sn coverage | Molecular / coordination evidence | Charge and spin | Energy / forces / ASE | Current decision |
|---|---|---|---|---|---|
| GFN1-xTB | tblite documents GFN1 parameterization through Z=86; Cu(29) and Sn(50) are included | Published Cu(I) ligand benchmark; less accurate Cu–L distances than GFN2 in that benchmark | Charge supported; ordinary GFN1 lacks a spin-dependent energy expression | Energy + forces; tblite has native ASE calculator | Low-priority geometry exploration only; no state ranking |
| GFN2-xTB | tblite documents parameterization through Z=86, including Cu(29) and Sn(50) | Published Cu(I) ligand benchmark reports 0.029 Å Cu–L bond-length MAE and 4.7° L–Cu–L angle MAE on that paper's benchmark set | Charge/multiplicity are exposed by tblite API, but standard GFN2 does **not** properly distinguish high-/low-spin energies | Energy + forces; tblite ASE calculator | Useful geometry-search baseline only; do not rank spin states |
| **spGFN2-xTB** | Spin-parameter coverage 1–56 and 72–86 includes Cu and Sn | Peer-reviewed TM90S spin benchmark: 90 transition-metal complexes, charges −4 to +3, multiplicities 1–6; published transition-metal geometry-search precedent | Adds spin-dependent energy term; tblite/xtb expose spin-polarization controls | Energy + gradients/forces; tblite ASE calculator exposes energy, forces, charge and multiplicity/spin controls | **Best immediate low-cost exploratory candidate**, still not Cu/Sn project-verified |
| spGFN1-xTB | Spin-parameter coverage includes Cu and Sn | Same spin-polarized method family; less compelling Cu geometry comparison than GFN2 | Spin-polarized extension addresses the parent GFN1 limitation | Energy + gradients; tblite/xtb API path | Secondary alternative, not preferred over spGFN2 |

Important qualifications:

1. The Cu-ligand benchmark is useful direct geometry evidence, but it is a limited Cu(I) set. It is not a validation of Cu-20, SnCu-20, Sn–O coordination or the project's relative-energy ordering.
2. The TM90S work evaluates 3d/4d/5d transition-metal complexes. Sn is a p-block element. The fact that Sn's atomic number is within the spGFN parameter range does not make Sn coordination validated by a transition-metal benchmark.
3. A spin-polarized xTB method is a meaningful improvement over its non-spin-polarized parent, but does not infer or resolve the project's oxidation states, ligand-field assignments, donor topology or broken-symmetry coupling.
4. The audited Pipeline runtime does not currently register an xTB calculator provider. An ASE wrapper is an API, not a completed Pipeline provider.

### 4.2 MACE model families

| Model | Element / data domain | Charge / spin | ASE outputs / runtime | Current applicability |
|---|---|---|---|---|
| **MACE-OMOL-0** | OMOL 100M, molecular/transition-metal/cation domain; official catalogue lists broad element coverage and OMol25 inventory includes Cu and Sn | Explicit graph-level total-charge and total-spin embeddings in the OMOL model/training configuration | MACE ASE calculator; energy and forces; Python/PyTorch, large checkpoint | High-priority exploratory candidate; no target Cu/Sn supported-cluster ranking validation |
| **MACE-POLAR-1** | OMol25 100M, 83 reported elements; public inventory includes Cu and Sn | Global charge and spin constraints; spin-resolved multipole densities; inference uses `atoms.info['charge']` and `atoms.info['spin']` | Dedicated ASE loader; energy and forces; requires `mace-torch >=0.3.16` and `graph_electrostatics==0.4.4` per current docs | Highest-priority MACE candidate for charge/spin-aware exploratory geometry work; not production verified |
| MACE-MH-1, `omol` head | 89 elements; OMOL/OMAT/OC20/MATPES multi-domain model; `omol` is the molecular/organometallic head | Exact charge/multiplicity conditioning semantics for this published head were not established by the reviewed model card; do not infer them from general MACE features | MACE ASE energy/forces; MACE v0.3.15 release documents `mh-1` and head selection | Candidate only after exact head and electronic-state semantics are verified |
| MACE-MP-0 | 89 elements, MPTrj bulk-crystal training | No suitable molecular multi-spin conditioning established | MACE ASE energy/forces | **Unsupported** for finite Cu/Sn coordination ranking despite element coverage |
| MACE-OFF23 | 10-element neutral organic chemistry domain; does not cover Cu or Sn | Not applicable to target open-shell metal complexes | MACE ASE energy/forces | **Unsupported** |

Why OMOL and POLAR matter: these are not generic materials-only potentials. OMOL uses molecular/transition-metal training data with explicit charge/spin embedding. POLAR adds long-range electrostatics and global charge/spin constraints. The public OMol25 species inventory lists Cu and Sn. That is credible reason to test them, but not proof that the training distribution adequately samples the project's exact Cu–O/Sn–O supported coordination motifs or that relative energies are accurate.

Why MACE-MH-1 is not automatically equivalent to MACE-OMOL-0: the `omol` head is relevant to organometallic chemistry, but the exact model-head inference semantics for this project's total charge/multiplicity must be demonstrated. Do not assume that because the MACE framework can embed charge/spin, every released checkpoint/head has that feature enabled and trained.

Why MACE-MP-0 is excluded: a model can list Cu and Sn among 89 elements while being trained for bulk crystals. This is not a transferable molecular coordination validation.

### 4.3 CP2K reference provider

The repo has a project-approved CP2K Quickstep/GPW protocol and a narrow real workflow path for `cp2k.geo_opt` followed by `cp2k.energy`. The existing contracts require explicit charge, multiplicity, spin/UKS, periodicity, Poisson, basis, pseudopotential, cutoffs and SCF settings. That is the appropriate existing route for physical reference calculations and final energies.

However, the existing integration report explicitly says that its tests use injected/fake APIs and do not connect to a live cluster or execute real production CP2K. Accordingly:

- The **method profile** is the project's reference protocol.
- The **Pipeline adapter** is available at code level.
- The **actual installed CP2K binary, basis/pseudopotential file hashes, KIND mappings and live execution** remain runtime gates.
- This audit does not change any CP2K protocol values and did not submit any jobs.

## 5. Per-provider machine-readable status summary

The accompanying JSON matrix is authoritative and includes exact provider IDs, version/model identifiers, element coverage, domain evidence URLs, charge/spin semantics, energy/force/ASE support, runtime, license, reference evidence, limitations and per-capability decisions.

| Provider ID | Status | Geometry search | Local optimization | Physical energy ranking |
|---|---|---|---|---|
| `cp2k.project_reference` | `PLANNABLE_ONLY` (protocol is project reference; runtime not verified) | GO via approved protocol | GO via approved protocol | GO as project reference with explicit state and thermodynamic cycle |
| `xtb.gfn2` | `PLANNABLE_ONLY` | Conditional exploratory | Conditional fixed-state pre-opt | NO-GO |
| `xtb.spgfn2` | `PLANNABLE_ONLY` | Conditional exploratory | Conditional fixed-topology/state pre-opt | NO-GO pending Cu/Sn validation |
| `mace.omol0` | `PLANNABLE_ONLY` | Conditional exploratory | Conditional after force/geometry benchmark | NO-GO |
| `mace.polar1` | `PLANNABLE_ONLY` | Conditional exploratory | Conditional after force/geometry benchmark | NO-GO |
| `mace.mh1` | `UNVERIFIED` | NO-GO pending head/state verification | NO-GO | NO-GO |
| `mace.mp0` | `UNSUPPORTED` | NO-GO | NO-GO | NO-GO |
| `mace.off23` | `UNSUPPORTED` | NO-GO | NO-GO | NO-GO |
| `xtb.gfn1` | `PLANNABLE_ONLY` | Low-priority exploratory | Conditional pre-opt | NO-GO |

No provider is assigned `VERIFIED`. No status in the live capability registry was modified.

## 6. What would promote a candidate to VERIFIED?

Do not perform these actions as part of this audit. They define the evidence required for a later owner-approved validation task:

1. **Identity pinning:** exact executable/package, model checkpoint and SHA-256, MACE head, calculator API, native runtime, device and dependency versions.
2. **Frozen domain references:** use existing approved Cu-20 and SnCu-20 structures and reference outputs; cover relevant Cu–O and Sn–O coordination motifs, charge and each approved multiplicity.
3. **Geometry/force validation:** compare donor-metal distances, coordination angles, topology retention, per-atom force MAE/RMSE, failure rate and post-surrogate CP2K reoptimization.
4. **Energy validation:** only compare matched states and consistent compositions/reaction cycles; quantify pairwise ordering errors and rank correlation against the CP2K reference.
5. **Spin validation:** verify each explicit charge/multiplicity state and test state ordering independently. No standard GFN1/GFN2 energy is accepted for cross-spin ranking.
6. **License/runtime:** check exact code, checkpoint, data and dependency terms; verify CPU/GPU runtime and model loading.
7. **Owner acceptance:** record thresholds and review the complete evidence package before changing a status to `VERIFIED`.

## 7. Failure modes and guardrails

- **Element coverage mistaken for chemistry coverage:** Cu/Sn in a model's species list is not evidence for supported Cu/Sn ligand complexes.
- **ASE wrapper mistaken for domain validation:** an energy/force API proves callability, not physical reliability.
- **Spin omitted or mis-encoded:** a calculator may accept a total charge yet silently use an inappropriate spin model or convention.
- **Coordination topology drift:** geometry optimizers may break or reform donor bonds; the explicit atom/bond/donor graph must be independently checked.
- **Reference-level mismatch:** OMOL/POLAR use an ωB97M-V family reference; the project's approved method is PBE-D3(BJ). Raw totals are not comparable.
- **Bulk model applied to molecules:** MACE-MP-0's 89-element coverage does not make it a molecular coordination potential.
- **Heuristic potential mistaken for physical energy:** STK construction potentials and placement scores remain geometry-building heuristics, not electronic energies.

## 8. Sources and retrieval record

All external sources below were accessed on **2026-11-30**. The JSON matrix contains the exact source URLs and candidate-level evidence mapping.

### Official model and API documentation

- [MACE repository and supported v0.3.x line](https://github.com/ACEsuit/mace)
- [MACE v0.3.15 release — MACE-MH-1, heads and element coverage](https://github.com/ACEsuit/mace/releases)
- [MACE foundation models, datasets, element coverage and licenses](https://github.com/ACEsuit/mace-foundations)
- [MACE-OMOL-0 release — OMOL 100M, charge/spin embeddings, ASL](https://github.com/ACEsuit/mace-foundations/releases)
- [MACE-POLAR-1 official docs — charge/spin, ASE inference and dependencies](https://mace-docs.readthedocs.io/en/latest/guide/polar_mace.html)
- [OMol25 validation dataset element inventory](https://materials.colabfit.org/id/DS_lcjsp7ctc1hy_0)
- [tblite ASE calculator documentation](https://tblite.readthedocs.io/en/latest/users/ase.html)
- [tblite Python API documentation](https://tblite.readthedocs.io/en/latest/api/python.html)
- [xtb releases and spin-polarization release history](https://github.com/grimme-lab/xtb/releases)

### Published chemistry evidence

- Neugebauer et al., 2023, [High-throughput screening of spin states for transition metal complexes with spin-polarized extended tight-binding methods](https://doi.org/10.1002/jcc.27185). TM90S comprises 90 transition-metal complexes; spGFNn-xTB introduces a spin-dependent energy term because standard GFNn-xTB cannot properly distinguish high-/low-spin states.
- [High-throughput computational workflow for ligand discovery in catalysis with the CSD](https://doi.org/10.1039/D3CY00083D). The paper's Cu(I) benchmark reports GFN2-xTB Cu–L bond-length MAE 0.029 Å and L–Cu–L angle MAE 4.7°; GFN1-xTB reports 0.073 Å and 4.6°, respectively. This is limited geometry evidence, not Sn or spin-state energy validation.

### Existing project evidence

- [Project-specific Cu/Sn model and CP2K method profile](https://github.com/Tuzhidingdong/Computation--pipeline/blob/integration/manifest-prepared-input-handoff-20261130/projects/corr_dft_v4_1/project_profile.json)
- [Current engine capability registry](https://github.com/Tuzhidingdong/Computation--pipeline/blob/integration/manifest-prepared-input-handoff-20261130/pipeline_contracts/scientific_planning/engines/capability_registry.json)
- [Current model plugin registry](https://github.com/Tuzhidingdong/Computation--pipeline/blob/integration/manifest-prepared-input-handoff-20261130/pipeline_contracts/scientific_planning/plugin_registry.py)
- [Existing CP2K → HPC → Data_analysis execution boundary and live-verification limitations](https://github.com/Tuzhidingdong/Computation--pipeline/blob/integration/manifest-prepared-input-handoff-20261130/docs/REAL_CP2K_HPC_INTEGRATION.md)
- [Existing CP2K upstream source/license audit](https://github.com/Tuzhidingdong/Computation--pipeline/blob/integration/manifest-prepared-input-handoff-20261130/docs/qa/CP2K_DFT_UPSTREAM_SOURCE_AUDIT_20261129.md)

## 9. Scope compliance

- No DFT/HPC calculations or experiments were submitted.
- No provider implementation, Pipeline registry or CP2K protocol was changed.
- No STK construction potential or heuristic placement score was treated as physical energy.
- No provider was promoted to `VERIFIED`.
