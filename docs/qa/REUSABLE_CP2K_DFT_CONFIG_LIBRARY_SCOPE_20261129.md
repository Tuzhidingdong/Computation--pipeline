# Reusable CP2K DFT Parameter Configuration Library — Implementation Scope

**Date:** 2026-11-29  
**Repository:** `Tuzhidingdong/Computation--pipeline`  
**Parent integration:** PR #31, branch `integration/t1-t4-evidence-dossier-20261129`  
**Starting PR #31 HEAD at task publication:** `a5d695c8e91630256602c9e6ac477a0314499289`  
**Task branch:** `feat/reusable-dft-config-library-20261129`  
**Status:** implementation task; keep the resulting PR Draft/open/unmerged.

## 1. Goal

Build a reusable, versioned CP2K DFT parameter configuration library and connect it to the existing Manifest → scientific planning → CalculationPlan → approved structure → CP2K input preparation path.

The objective is to stop rebuilding routine CP2K inputs from scratch. Normal cases should resolve a suitable, reviewed configuration profile, combine it with the actual structure and task, and use the existing CP2K builder. Only missing coverage, conflicting scientific choices, or failed numerical validation should trigger extra research or a decision request.

**Do not create a second CP2K input renderer, a second workflow engine, a second Artifact registry, or a new parallel CalculationPlan schema.**

## 2. Upstream products to inspect and migrate from

The following are concrete, existing implementations. Read their actual source, configuration files, tests, version history and license before deciding what to reuse.

### A. pymatgen CP2K input sets — primary reusable model

- Docs: https://pymatgen.org/pymatgen.io.cp2k.html
- CP2K input-set module: https://github.com/materialsproject/pymatgen/blob/main/src/pymatgen/io/cp2k/sets.py
- Inputs / basis / potential parsing: https://github.com/materialsproject/pymatgen/tree/main/src/pymatgen/io/cp2k
- License: MIT (preserve its copyright/license notice if code or substantial content is copied).
- Important design: `DftSet` plus task-specific sets such as relaxation/static sets; tested baseline settings with targeted overrides; explicit per-element basis/potential and element defaults.
- Important caveat: current documentation identifies `CP2K_VERSION = 'v2022.1'` in this module. Do not assume its version validator fully supports the actual target CP2K 2025.x runtime merely because input generation works.

### B. atomate2 CP2K InputGenerator — primary configuration-library pattern

- API: https://materialsproject.github.io/atomate2/reference/atomate2.cp2k.sets.base.Cp2kInputGenerator.html
- Source: https://materialsproject.github.io/atomate2/_modules/atomate2/cp2k/sets/base.html
- Repository: https://github.com/materialsproject/atomate2
- Inspect `BaseCp2kSet.yaml`, `BaseAllSet.yaml`, `Cp2kInputGenerator`, `user_input_settings`, `config_dict`, `_get_basis_file`, and `_get_potential_file`.
- License: modified BSD; retain required copyright, conditions and disclaimer if any code/config content is copied.
- Important design: declarative YAML base sets, structure-aware input generation, deterministic user overrides, and explicit shipping of required basis/potential files when runtime data-file availability cannot be assumed.
- Important caveat: atomate2/Materials Project defaults target its own materials workflows. Do not transplant its periodic bulk/k-point/smearing assumptions into finite clusters, isolated molecules, supported clusters or slabs.

### C. AiiDA CP2K plugin — provenance/parameter-handling reference only

- Repository: https://github.com/aiidateam/aiida-cp2k
- License: MIT.
- Inspect calculation input mapping, parser, restart/input provenance, and the current plugin API.
- Reuse the useful provenance/parameter-handling ideas only. Do not add AiiDA, RabbitMQ, PostgreSQL or a second workflow runtime to this Pipeline; WorkflowStore and Data_analysis remain the owners of their existing responsibilities.

### D. CP2K official method and data references — technical authority

- Basis sets: https://manual.cp2k.org/trunk/methods/dft/basis_sets.html
- Pseudopotentials: https://manual.cp2k.org/trunk/methods/dft/pseudopotentials.html
- CUTOFF / REL_CUTOFF convergence: https://manual.cp2k.org/trunk/methods/dft/cutoff.html
- DFT method overview: https://manual.cp2k.org/trunk/methods/dft/index.html

Current official guidance distinguishes Gaussian basis quality from grid CUTOFF, recommends matching basis/pseudopotential pairs, and prefers the matching `BASIS_MOLOPT_UZH` / `POTENTIAL_UZH` protocol for new GPW production inputs when that pair exists for the element and functional family. Older MOLOPT/GTH pairs remain important for reproducing established methods. The cutoff tutorial describes a systematic two-dimensional convergence procedure; its sample numbers are not universal production defaults.

Record the exact documentation version/revision and actual data-file version/hash used. Do not bundle or redistribute CP2K data files until their terms are checked. A profile that only names a file does not prove the target execution environment contains it.

## 3. Reuse-first audit deliverable

Before implementation, add a concise source audit to the task report containing:

- upstream repository, exact release/tag or commit SHA, file paths and source URLs;
- license and exact reuse decision (reuse as dependency, migrate configuration values, adapt pattern only, or reject);
- which profile values/settings were actually extracted and their exact upstream locations;
- which upstream assumptions are periodic-bulk-specific or otherwise unsuitable for our finite/non-periodic supported models;
- Python/runtime compatibility and whether any new runtime dependency is truly necessary;
- the exact boundary retained for the existing `chem-scitoolkit` CP2K Builder and linter.

Do not stop after the audit. Implement the library and flow integration below.

## 4. Our library: required behavior

Create a Pipeline-owned, declarative, versioned profile library. Use the repository's established data/config formats and validation conventions; avoid unnecessary new frameworks.

Each profile must carry, at minimum:

- stable `profile_id`, semantic `profile_version`, schema version, status and content SHA-256;
- intended system family (at least distinguish periodic bulk, slab/surface, isolated molecule/cluster and finite supported cluster; add another family only when its assumptions are explicit);
- calculation task(s) supported by the existing CalculationPlan contract (initially geometry optimization and single-point energy only);
- CP2K method family / XC and dispersion policy;
- per-element KIND basis and pseudopotential selectors, including basis/potential library filenames and valence-electron metadata when source data provides it;
- initial CUTOFF / REL_CUTOFF and SCF settings with applicability and validation status;
- periodicity, Poisson boundary/solver policy, centering and conditional k-point/smearing policy;
- parameters that must come from the actual project chemistry/Manifest/approved structure (not silently defaulted), especially total charge, multiplicity, spin state, per-atom KIND mapping and structure cell;
- exact source references, upstream versions/commits, source file paths/line or YAML key locations, license notices, rationale, known limitations and validation evidence.

Support simple deterministic composition of:
1. applicable base system-family profile;
2. task-specific overlay;
3. explicit project-approved overrides.

Document precedence, merge rules and profile selection. Conflicts must be reported, not resolved by arbitrary ordering. A profile must never mutate the approved structure or invent geometry.

Profiles must be data, not Python branches full of hard-coded chemistry cases.

## 5. Seed profiles and truthful status

Migrate useful, real settings from the upstream implementations and CP2K official data/docs. At minimum deliver:

- a periodic solid/bulk reference profile based on audited pymatgen/atomate2 configurations;
- an isolated molecule/finite-cluster reference profile only where an inspected upstream set actually supports that use;
- a finite supported-cluster profile contract that explicitly handles non-periodic boundaries and KIND mapping. Do not fabricate a fully validated scientific profile if upstream evidence does not support one;
- task overlays for the current supported `cp2k.geo_opt` and `cp2k.energy` operations where appropriate.

Every seed must have an honest state, e.g. `REFERENCE_ONLY`, `CANDIDATE`, `APPROVED`, `VALIDATED_FOR_SCOPE`, or `INCOMPATIBLE`. An upstream default is not automatically approved for our project. Do not label a profile production-approved merely because it appears in a mature library.

Only a profile explicitly owner-approved for its stated applicability may be emitted to the existing planner as an `approved_profile` source. A candidate/reference profile may be surfaced in the DFT method report but must remain a candidate and must not silently satisfy a production CalculationPlan gate. Do not grant owner approval on the user's behalf.

If no existing mature profile supports a given family (particularly a finite supported catalyst cluster), say so and provide a well-defined candidate contract with unresolved fields instead of inventing numeric defaults.

## 6. Integration with current Pipeline — reuse the exact existing path

Current parent PR #31 starting HEAD `a5d695c8e91630256602c9e6ac477a0314499289` contains:

- `pipeline_contracts/scientific_planning/engines/method_planner.py`: provenance-first `MethodPlanner`; it deliberately has no scientific defaults and recognizes `project_profile` / `approved_profile` sources.
- `pipeline_contracts/scientific_planning/engines/method_projection.py`: strict MethodPlan → existing CalculationPlan projection.
- `pipeline_contracts/calculation_plan.py`: canonical CalculationPlan schema/validation.
- `ProjectPipeline.prepare_cp2k_inputs()`: requires the explicitly approved/frozen structure and Plan, calls the pinned chem-scitoolkit `CP2KInputBuilder.build_finite_system()`, invokes its validator, registers the generated input through Data_analysis and verifies the input Artifact SHA/parentage.

Integrate the profile resolver as a source adapter **before/inside the existing MethodPlanner source-resolution path**. It must produce the existing planner's source-record shape and reuse its precedence, conflict, missing-field, approval and provenance rules. Do not replace or weaken those rules.

After the resolver produces a complete, approved MethodPlan, continue through the existing MethodPlan → CalculationPlan → current pinned chem-scitoolkit Builder → linter → Data_analysis Artifact path. The generated CP2K input's provenance/report must identify the selected profile ID/version/SHA and all project overrides, in addition to the existing Plan, structure, Builder and input hashes.

The profile's KIND definitions must be checked against the actual approved ASE structure:
- every actual element must have an explicit compatible KIND definition;
- ambiguous multiple KIND labels for one element require the existing explicit atom_id-to-KIND mapping;
- basis/potential pair must be compatible with the XC family and the same CP2K data protocol;
- valence-electron count must agree with the selected pseudopotential where available;
- actual basis/potential data files must be checked in the configured runtime or explicitly recorded as a runtime preflight requirement.

Do not duplicate input syntax rendering, artifact registration, approval, workflow persistence or CalculationPlan validation.

## 7. Normal workflow behavior

When a Manifest target reaches method planning:

1. infer only the target's system family and calculation task from its evidenced model/target metadata;
2. locate applicable profiles using explicit applicability rules;
3. if exactly one applicable owner-approved profile exists, resolve it automatically and apply explicit project overrides;
4. if multiple profiles match, display their differences and ask for a profile decision; do not pick by filename or arbitrary ordering;
5. if only reference/candidate profiles match, include them in the DFT method-selection report and mark the target as awaiting profile approval;
6. if no profile matches, report the unsupported family and exact missing coverage;
7. never default total charge, multiplicity, spin, magnetic initialization, cell, periodicity or Poisson model from a generic profile when the project evidence/structure does not justify it;
8. if convergence evidence is required for the target property, create/describe a bounded cutoff/REL_CUTOFF (and where needed basis) convergence plan; do not pretend upstream example values are convergence results.

Normal cases should use the already-approved profile without a new web literature search for every input. Targeted online literature research and additional calculations are exception paths.

## 8. DFT method-selection report

Generate a concise report for each target that records:

- selected profile ID/version/status/content SHA;
- exact parameter values and whether each came from profile, Manifest/project evidence, explicit approved override, actual structure or runtime capability;
- source URL/file/key/commit for reusable profile values;
- rejected or competing profiles and reason;
- missing/ambiguous science fields and approval state;
- basis/potential compatibility and per-element KIND mapping result;
- CP2K version/data file checks;
- cutoff/basis convergence evidence or explicitly pending tests.

Do not generate a giant literature review for a routine profile match. The report should be short for normal cases and detailed only for exceptions.

## 9. Tests and acceptance

Add real executable code and tests. At minimum:

1. profile schema, hash, version and source-reference validation;
2. deterministic profile selection, overlay/override semantics and conflict detection;
3. approved profile resolves; candidate/reference profile remains non-executable pending approval;
4. system-family mismatch (e.g. periodic bulk profile against isolated finite cluster) is rejected;
5. missing element, mismatched XC/basis/pseudopotential family, invalid valence mapping and absent data file are reported without fallback;
6. charge/multiplicity/spin/KIND ambiguity are never guessed;
7. exact CP2K version mismatch is reported and prevents false production-ready status;
8. profile provenance survives MethodPlanner → MethodPlan → CalculationPlan → CP2K input preparation record and registered Artifact;
9. existing CP2K Builder and validator are reused; no alternate renderer is introduced;
10. representative synthetic ASE structures exercise at least one supported profile family and one intentionally unsupported/mismatched family;
11. existing MethodPlanner/CalculationPlan/ProjectPipeline tests remain green.

Hosted CI is not evidence of a real CP2K calculation. Do not run CP2K, submit HPC/Slurm, approve a scientific model/profile, alter user data or use the local Agent for development. No production computation is authorized by this task.

## 10. Delivery

- Implement on `feat/reusable-dft-config-library-20261129`, based initially on parent PR #31 HEAD `a5d695c8e91630256602c9e6ac477a0314499289`; first inspect the live PR #31 head and preserve its newest changes if it advanced.
- Add the source audit, profile schema/data, resolver/adapter, report, tests and concise user documentation.
- Record every copied/upstream-derived file's license attribution and source revision.
- Run focused tests, full `pytest`, `python -m compileall`, exact-HEAD GitHub Actions; report commands, exit codes, counts, skips/warnings and exact SHA.
- Request independent Agent C review of the exact final HEAD; fix all findings or report them explicitly.
- Keep this PR Draft/open/unmerged. Do not modify PR #31 or PR #32 branches directly, main, the existing chem-scitoolkit Builder or Data_analysis.
- If a required public source or existing Pipeline API cannot be verified, report the precise blocker; do not invent compatibility or success.
