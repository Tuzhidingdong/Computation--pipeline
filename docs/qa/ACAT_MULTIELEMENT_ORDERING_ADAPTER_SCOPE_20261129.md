# Optional multi-element structure adapter — ACAT integration task

Date: 2026-11-29  
Target branch: `feat/acat-multielement-ordering-adapter-20261129`  
Parent PR: [Computation--pipeline #31](https://github.com/Tuzhidingdong/Computation--pipeline/pull/31)  
Base point at branch creation: `31443dcd17a117a0899626da28be528559e5f675`

## Goal

Add an optional, reusable multi-element chemical-ordering capability to the existing structure-generation plugin system. Prefer an adapter around a maintained upstream library over writing a new alloy-ordering algorithm. Keep the existing ASE unary cluster route working unchanged.

**Primary candidate: ACAT 2.0.3.** Its documented `SymmetricClusterOrderingGenerator` accepts an existing ASE `Atoms` nanoparticle template, a list of elements, and an explicit composition and can generate symmetry-distinct chemical orderings. Its `SymmetricSlabOrderingGenerator` is a possible later surface route, but do not expand scope unless the same tested adapter design naturally supports it.

- ACAT documentation: https://asm-dtu.gitlab.io/acat/build.html
- ACAT package/version/license/dependencies: https://pypi.org/project/acat/2.0.3/
- Alternative comparison: icet SQS documentation: https://icet.materialsmodeling.org/moduleref/tools.html
- Alternative comparison: pymatgen disorder/SQS documentation: https://pymatgen.org/pymatgen.transformations.html

ACAT 2.0.3 declares LGPLv3, depends on ASE and NetworkX; ASAP3 is optional/recommended rather than a core requirement and does not support Windows. Audit the exact package metadata, transitive dependencies, Python/ASE compatibility, and license before integration. Do not add ASAP3 as a mandatory dependency.

## Required implementation

1. Inspect the current registry, plugin contracts, builder receipts, dependency policy and test matrix at the live PR #31 head. Add ACAT as an **optional capability** behind the existing plugin/Tool interface, with a narrow adapter; do not create a parallel registry or a second structure/artifact format.
2. Consume a real, already-built ASE `Atoms` seed template from an upstream builder or a verified structure Artifact. ACAT is an ordering tool, not a seed-geometry generator. Never fabricate a geometry from a formula alone.
3. Require explicit source-backed/approved element identities, exact integer composition, site eligibility/constraints, run mode, generation bound and seed. Convert to ACAT input representation only in a lossless documented way. Never silently pick a composition, ordering or preferred candidate.
4. Support deterministic bounded enumeration. Prefer systematic enumeration for small enough symmetry spaces. If stochastic generation is used, require an explicit seed and documented concentration tolerance, then validate every output against the exact required integer composition; reject near-composition results. No unbounded generation.
5. Preserve the seed geometry and atom identity. Record any coordinate or permutation behavior of the selected ACAT API. Validate every candidate by ASE read-back: exact atom count, exact per-element counts, finite coordinates, unchanged intended geometry within documented tolerance (unless an explicitly authorized geometry operation says otherwise), cell/PBC, and stable atom identity mapping.
6. Persist one immutable candidate per distinct ordering with exact provenance: input template Artifact ID/SHA, element/composition request and evidence refs, ACAT and ASE versions, generator class/API, all parameters, symmetry settings, run mode, random seed, candidate ordering/mapping, output SHA-256, and read-back validation. No candidate may be overwritten; retry is idempotent.
7. The capability must report `TOOL_UNAVAILABLE` cleanly when the optional dependency is absent or incompatible. Unary ASE structure generation must not import ACAT or fail because ACAT is missing. Optional package installation must not mutate or upgrade the user's environment as a side effect.
8. Keep candidate review and scientific approval semantics. Generating an ordering is not scientific validation or a model approval. Do not assign support/challenge polarity, ranking, energy preference or a recommendation without actual assessed evidence.

## Tool selection assessment

Document a concise evidence-based comparison:
- **ACAT:** primary candidate for finite nanoparticle alloy chemical ordering because its API directly accepts an ASE nanoparticle template and generates symmetry-distinct multi-element orderings.
- **icet:** candidate for bulk/lattice alloy SQS when a well-defined parent lattice and ClusterSpace exist; not a drop-in replacement for finite nanoparticle site ordering.
- **pymatgen/enumlib/mcsqs:** candidate for crystallographic disordered-site enumeration/SQS, but assess external executable requirements and whether it fits finite nanoparticles before selecting.
Do not integrate all libraries “just in case”. Implement ACAT first only if version, license and environment checks pass; otherwise report the precise incompatibility and recommend the next viable option.

## Scientific boundary for the current CORR project

The frozen v4.1 CORR validation project explicitly defines a unary Cu13 cluster anchored on two different support motifs and states that Cu-Sn alloying is **not** intended. Sn belongs in the support motif, not in a Cu-Sn alloy cluster. Therefore:
- Do not apply ACAT to change the v4.1 Cu13 cluster into Cu-Sn.
- Do not claim that multi-element ordering solves the support atom graph, donor assignment, chelation topology, cluster docking/anchoring, or complete supported-model construction.
- Do not block the independent single-element Manifest targets or existing unary ASE path on this optional capability.
- Test the ACAT route on a clearly labelled synthetic binary nanoparticle fixture, e.g. a synthetic Ni-Pt seed or another non-project fixture, with no claims about the user's actual CORR chemistry.

## Tests and acceptance

- Unit tests for missing optional dependency, incompatible API/version, input schema, exact composition, duplicate/symmetry-equivalent candidates, deterministic seed, bounded generation and provenance.
- Integration test against ACAT's actual public API using a small synthetic binary ASE nanoparticle template. Verify at least two distinct valid ordering candidates when the chosen fixture's symmetry permits; otherwise document why the fixture has fewer unique outputs and use another fixture. Verify exact atom count and element counts for every candidate.
- Negative tests must prove no candidate/Artifact is written for unsupported composition, invalid seed/template, non-integer counts, near-composition output, or invalid read-back.
- Confirm all unary ASE tests still pass without ACAT installed.
- Run focused tests, full pytest, compileall, and exact-HEAD GitHub Actions. Report exact tested SHA, commands, exit codes, test totals, skips and warnings.
- Include a concise QA report with dependency/license audit, API/version evidence, design choice, known boundaries, generated synthetic artifact hashes and how the optional package is installed in a clean environment.

## Execution / branch rules

- Online Coding Agent develops on this branch only, starting from its existing base. Preserve concurrent updates; no reset, force-push, overwrite, or modifications to PR #31's branch.
- Once implementation commits exist, open/update a Draft PR targeting `integration/t1-t4-evidence-dossier-20261129` (PR #31 branch). Keep it separate from the unary Manifest execution task.
- Do not merge. Request independent Agent C review of the exact implementation SHA and CI run.
- No Local Windows Agent, HPC, CP2K production calculation or user-environment package installation in this coding task.
