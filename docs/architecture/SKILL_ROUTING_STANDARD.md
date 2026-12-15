# Skill Frontmatter and Routing Standard

## 1. Purpose and ownership

The repository has one top-level computation router: `skills/computation-pipeline/SKILL.md`. It classifies the user's requested calculation and hands a bounded task to one task Skill. Task Skills own task-specific procedures; the router owns intake, routing, safety checks, and the handoff. Neither layer may replace the checked-in CLI, adapters, scientific evidence, owner decisions, or backend execution contracts.

The intended routing shape is:

```text
User request + supplied project artifacts
                 |
                 v
       computation-pipeline
          (single router)
                 |
       explicit task classification
                 |
       +---------+----------+-----------+
       |         |          |           |
       v         v          v           v
     static    relax       md       electronic
   task Skill task Skill task Skill task Skill
```

The four task names are stable routing targets. This standard does not create placeholder Skills or imply that a task Skill exists before its `SKILL.md` and implementation are actually added. Until a task Skill is present, the router uses the supported repository CLI path or reports the capability as unavailable; it must not invent a substitute procedure.

## 2. Required frontmatter

Every new `SKILL.md` must begin with a YAML frontmatter block containing exactly these required fields:

| Field | Contract |
|---|---|
| `name` | Unique lowercase kebab-case identifier; 1–64 characters. |
| `description` | What the Skill does and when to route to it; 20–1,024 characters. |
| `license` | The actual SPDX identifier or explicit license label applicable to this Skill; 1–128 characters. Do not guess the license. |
| `compatibility` | Required runtime, tools, versions, network and credential constraints; 10–512 characters. |
| `scope` | A bounded object with a routing `kind`, explicit `include` list, and optional `exclude` list. |

`scope.kind` must be one of `router`, `task`, `reference`, or `vendor`. `scope.include` contains 1–12 unique, non-empty strings, each no longer than 160 characters. `scope.exclude`, when present, contains at most 12 unique strings with the same per-item bound. Unknown scope keys are rejected.

Optional top-level fields are limited to `allowed-tools` and `metadata`. `allowed-tools` is either a string of at most 256 characters or a unique list of 1–16 tool names, each at most 64 characters. `metadata` accepts only the bounded keys `version`, `skill-author`, `integration-base`, `last-reviewed`, and the constrained `openclaw` environment declaration. Unknown metadata keys are rejected. All nested objects and arrays have explicit size limits; arbitrary nested declarations, YAML anchors, aliases, duplicate keys, and non-string mapping keys are not accepted.

The canonical task-Skill template is:

```yaml
---
name: computation-pipeline-static
# Describe the capability and the request patterns that should route here.
description: Performs a single-point calculation for an explicit, validated structure without changing its geometry.
# Replace with the actual license applying to this Skill; do not copy a guessed value.
license: <declared-license>
compatibility: Python 3.11+ and the exact repository CLI/backend integrations supported by this Skill.
scope:
  kind: task
  include:
    - single-point energy calculation on an explicit structure
  exclude:
    - geometry optimization
    - molecular dynamics trajectory generation
metadata:
  version: "1.0.0"
  skill-author: "<maintainer-or-team>"
---
```

The placeholder values must be replaced before the file is committed. The authoritative machine-readable contract is `schemas/skill_frontmatter.schema.json`; run `python scripts/validate_skills_schema.py` before opening a PR.

### Existing-file compatibility

The baseline predates the required `license` and `scope` fields. To avoid rewriting unrelated Skills or vendored upstream material, the validator applies the schema's restricted `legacyFrontmatter` definition only to the seven exact baseline paths listed in `scripts/validate_skills_schema.py`. This exception does not make those files examples of the new standard, and it is not inherited by new files or new directories. When an existing Skill is next intentionally revised, add its real license and bounded scope and remove its path from the legacy allowlist. The strict root schema always requires all five fields.

## 3. Router responsibilities

The router must:

1. Identify the requested scientific task from explicit user intent and supplied artifacts, not from a filename or a single ambiguous keyword.
2. Confirm whether the user wants a single-point calculation, geometry optimization, molecular dynamics, or electronic-property analysis. Ask one focused clarification when the requested task is ambiguous.
3. Resolve the target project/run, model identity, input structure or complete existing input deck, backend, and explicit owner-approved settings through the repository's existing intake and CLI paths.
4. Check that the selected task Skill exists and that the request is within its declared `scope.include` and outside `scope.exclude`.
5. Hand off only the required source-backed context, unresolved fields, and requested outputs. Preserve immutable IDs, source references, checksums, and decision state.
6. Stop on missing scientific information, conflicting sources, unavailable capability, or required owner approval. A blocker is a valid result; it is not permission to guess.

The router is not a universal calculation recipe. It should remain concise and delegate detailed task procedures rather than duplicate them.

## 4. Task routing boundaries

| Task Skill | Route here for | Keep out of this route |
|---|---|---|
| `static` | A single-point energy or property calculation on a supplied/approved fixed structure. Geometry is not optimized. | Geometry optimization and trajectories. |
| `relax` | Ionic/atomic and, where explicitly requested, cell relaxation with declared constraints and convergence policy. | Single-point-only tasks and MD trajectories. |
| `md` | Molecular-dynamics trajectories with an explicitly defined ensemble, temperature/pressure policy, integration step, duration/step count, and initial structure. | Static energy and geometry-only minimization. |
| `electronic` | Electronic-structure follow-up such as band structure, DOS/PDOS, charge density, population/orbital analysis, or other explicitly named electronic observables. | Unspecified requests to "analyze" results without naming the desired observable. |

A request may require an ordered composition of task Skills, such as `relax` followed by `static` and then `electronic`. The router must preserve the dependency order and pass the exact upstream structure/artifact identity and hash. Do not collapse several scientific stages into a single generic task label.

## 5. Non-negotiable scientific guardrails

### 5.1 Structure must be real and identified

- Before a structure-dependent calculation, require an actual structure artifact with a readable, supported representation, or a complete existing input deck whose structure can be inspected.
- A chemical formula, target composition, phase name, or verbal description alone is not an atomic structure. Do not fabricate coordinates, connectivity, site ordering, cell vectors, slab termination, adsorbate placement, or atom indices.
- If the structure is absent, incomplete, ambiguous, or inconsistent with the selected model, stop and ask the user to provide/identify it or explicitly authorize a separately defined, source-backed structure-construction workflow. Never silently route around the missing structure.

### 5.2 Never invent pseudopotentials, basis sets, or parameters

- Never fabricate, rename, synthesize, or claim availability of pseudopotential files, basis-set files, exchange-correlation data, classical potentials, ML potentials, or other external parameter assets.
- Use only an exact user-supplied asset or a file resolved from a configured, inspectable library. Verify element/species coverage, engine compatibility, version/source where available, and file identity/checksum before use.
- If a required file or supported mapping is missing, report the exact missing asset and request an owner-supplied or explicitly approved source. Do not substitute a "similar" file or silently change the engine/method.
- Do not invent scientific settings such as functional, charge, spin/multiplicity, Hubbard parameters, cutoffs, basis quality, k-point mesh, dispersion model, constraints, thermostat/barostat, timestep, temperature, pressure, or convergence thresholds. An operational default may be used only when the repository contract explicitly registers it as such and the result preserves that provenance; it is not scientific evidence or owner approval.

### 5.3 Preserve approval and execution boundaries

- A candidate structure, generated input, successful syntax check, or completed planning step is not scientific approval.
- Never mark a model selected, approved, frozen, or calculator-ready without the existing evidence-backed owner decision and validation flow.
- Never submit HPC/Slurm work or trigger production execution merely because a task Skill was selected. Respect the repository's backend authorization and execution gates.
- Report blockers and the exact missing decision/data rather than producing a plausible-looking but unsupported calculation package.

## 6. Required task handoff

A router-to-task handoff should carry, where applicable:

- task identifier (`static`, `relax`, `md`, or `electronic`) and requested observable;
- Project ID and Project Run ID, plus immutable Manifest/Artifact IDs and SHA-256 values;
- exact structure source, format, identity/hash, composition and scope as already established by evidence;
- selected backend/engine and version only when explicitly resolved;
- each scientific parameter with its source/owner-decision reference, or a named unresolved slot;
- constraints, requested outputs, and dependency order;
- approval, freeze, and execution state without upgrading any state during routing.

A task Skill must return its blockers, warnings, asset resolution evidence, generated artifact identities, and validation results. The router must not discard or reinterpret that provenance when reporting to the user.

## 7. Maintenance and validation

- Keep `skills/computation-pipeline/SKILL.md` as the sole top-level router unless an explicit architecture decision replaces it.
- Give each task Skill one bounded responsibility and an explicit include/exclude scope. Avoid wildcard routing statements such as "handles all calculations" or "use for any scientific task".
- Do not add undocumented frontmatter keys. Extend the JSON Schema and its negative tests first when the repository genuinely needs a new bounded metadata field.
- Run:

  ```bash
  python -m pytest tests/test_skill_schema_validation.py -q
  python scripts/validate_skills_schema.py
  ```

- The `Validate Skill Frontmatter Schema` GitHub Actions workflow runs these checks whenever a Skill, schema, validator, standard, or related test changes.
