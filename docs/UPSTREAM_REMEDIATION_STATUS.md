# Upstream Remediation Status

**Audited:** 2026-11-29  
**Purpose:** Track actual upstream Skill/repository remediation separately from Pipeline-side adapters and test doubles.  
**Governing instruction:** [UPSTREAM_SKILL_GAP_REMEDIATION_TASK_v1.0.0.md](UPSTREAM_SKILL_GAP_REMEDIATION_TASK_v1.0.0.md)  
**Original capability audit:** [EXISTING_SKILL_CAPABILITY_AUDIT.md](EXISTING_SKILL_CAPABILITY_AUDIT.md)  
**Pipeline audit:** See the three-stage assessment and PR inventory in the root [STATUS.md](../STATUS.md).

> Important scope correction: a Pipeline PR calling an upstream API, or passing a fake API in CI, does not prove that the upstream repository remediation is implemented, merged, or accepted. This tracker records upstream work separately from the Pipeline integration layer.

## Status vocabulary

- `IMPLEMENTED_IN_PR`: implementation exists in an identified open PR; not merged.
- `HOSTED_TESTED`: hosted automated tests passed; fake/mock tests are identified as such.
- `INTEGRATED`: the relevant code path actually calls the upstream API or Skill.
- `LOCAL_ACCEPTANCE_PENDING`: owner-side test against the actual pinned upstream checkout, local installation, credentials or cluster has not been evidenced.
- `BLOCKED`: required upstream change/connection/acceptance is absent or awaiting an external prerequisite.

A skipped Hosted CI integration test is not a pass. A successful mock contract test is not a live upstream test.

## Baseline revisions recorded by the original audit

| Repository | Audited revision | Work branch | PR | Original upstream remediation state |
|---|---|---|---|---|
| chem-scitoolkit | `87a061b309bbb9fdf4461d2d1d2873dbfd8681fb` | No verified merged remediation branch in this Pipeline audit | Separate upstream PR must be reviewed independently | BLOCKED pending upstream implementation/acceptance |
| Data_analysis | `5684c6a762ac09caf24661c987b2e7a97eb0e2e7` | Pinned integration checkout noted below is from a later open PR | Data_analysis PR #11 | BLOCKED pending real post-fix API acceptance and upstream PR disposition |
| BeiLong_HPC (private) | `40ce15a9285e94f4abf1418361387e90e850a899` | No change planned in original audit | — | No wholesale rewrite; adapter mapping in Pipeline PR #1 |
| UCAS_hpc (private) | `ebde5c1e76432d7e0d6728da804fb62dc5f84583` | No change planned in original audit | — | No wholesale rewrite; adapter mapping in Pipeline PR #1 |

The baseline SHAs above are preserved from the original audit. They are not asserted to be the current default-branch HEADs of those repositories.

## Requirement tracker

| ID | Requirement | Target | Calibrated status | Evidence / boundary |
|---|---|---|---|---|
| CST-1 | Finite/non-periodic CP2K input builder | chem-scitoolkit | BLOCKED | Pipeline PR #1 refers to `chem-scitoolkit.CP2KInputBuilder.build_finite_system`, but its tests inject a fake CST API. That does not establish the upstream builder's current implementation, merged state or real input validation. |
| CST-2 | Task-aware CP2K output validation | chem-scitoolkit | BLOCKED | PR #1's RealCSTAdapter contract tests use injected/fake runners; no actual upstream parser execution against a live CP2K output was recorded here. |
| CST-3 | Distinguish true Bader from calibrated Hirshfeld estimate | chem-scitoolkit | BLOCKED | No Pipeline PR is evidence that the upstream charge-analysis implementation has been remediated or scientifically validated. |
| CST-4 | CP2K PDOS parsing and normalization | chem-scitoolkit | BLOCKED | No upstream implementation/acceptance evidence in the reviewed Pipeline PRs. |
| CST-5 | Cube grid, density-difference and vacuum-reference validation | chem-scitoolkit | BLOCKED | No upstream implementation/acceptance evidence in the reviewed Pipeline PRs. |
| CST-6 | ASE vibration/thermochemistry wrapper | chem-scitoolkit | BLOCKED | Pipeline PR #3 records the planned ASE/CP2K Sub-Hessian protocol; PR #1's CST fakes do not prove the upstream thermochemistry wrapper. |
| CST-7 | Configurable publication figure profiles | chem-scitoolkit | BLOCKED | No upstream implementation/acceptance evidence in the reviewed Pipeline PRs. |
| DA-1 | DFT artifact format registration | Data_analysis | BLOCKED | Pipeline PR #1/#5/#6/#9/#10 call public Data_analysis APIs or fake them. This does not prove the separate Data_analysis format-registration change has been merged and locally accepted. |
| DA-2 | Reader and operation registration | Data_analysis | BLOCKED | Pipeline integration tests do not establish the actual upstream reader/operation registry state. |
| DA-3 | DFT provenance/evidence linking | Data_analysis | BLOCKED | Mock Data_analysis records and Pipeline-side references do not replace real upstream Artifact/Analysis Run/Evidence registration acceptance. |
| HPC-1 | BeiLong adapter mapping | Computation--pipeline | IMPLEMENTED_IN_PR; HOSTED_TESTED; LOCAL_ACCEPTANCE_PENDING | PR #1 documents the existing SSH config, SCP flow, scheduler template, Skill Job Record and resume/reconcile logic. Its tests use fake/injected HPC APIs; no live connection/job was performed. |
| HPC-2 | UCAS adapter mapping | Computation--pipeline | IMPLEMENTED_IN_PR; HOSTED_TESTED; LOCAL_ACCEPTANCE_PENDING | PR #1 documents the existing `hpc` alias, upstream CP2K Slurm template, module/account/resource conventions and Skill Job Record. Live module/version check and cluster acceptance remain pending. |
| EXT-1 | External tool/license/version inventory | Computation--pipeline | IMPLEMENTED_IN_PR; LOCAL_ACCEPTANCE_PENDING | The original inventory exists; PR #6 adds an external Skills/license audit and PR #7 records versions/licenses for Packmol/ASE/pymatgen/RDKit. Owner-side confirmation of the actual installed versions and paired CP2K 2025 library files remains pending. |
| INT-1 | Cross-repository mock contract tests | Computation--pipeline | HOSTED_TESTED; LOCAL_ACCEPTANCE_PENDING | PR #1/#5/#6 hosted mock suites passed; PR #9/#10 hosted real Data_analysis integration is intentionally skipped. The pinned real Data_analysis integration still requires local execution. |

## Cross-repository integration evidence

### Data_analysis — exact pinned integration target

- Pipeline PR #9/#10 pins the Data_analysis checkout at `489ac0da2999e002add50d8181d8cb92274c7d05` (Data_analysis PR #11 revision used by that test).
- Hosted CI deliberately marks `tests/integration/test_data_analysis_pr11_artifact_chain.py` skipped because the external repository cannot be checked out in that hosted workflow. This is **not** a successful real-API test.
- Pipeline PR #9 comment `7240813446` records a real local run against the pinned API: MAIN/SI source registration, derived artifact registration and Evidence Package registration passed, then the Dossier path failed because `persist_literature_evidence_package()` omitted `package_id` from its return mapping.
- Pipeline PR #10 adds the minimal `package_id` return and a regression assertion. The reviewed PR #10 report does not include a new local run against the exact pinned Data_analysis checkout after this correction. Keep DA-1…DA-3 **BLOCKED** and `LOCAL_ACCEPTANCE_PENDING` until that run is recorded.
- Do not read Data_analysis registry JSON directly or substitute synthetic registry entries for actual public API results.

### chem-scitoolkit

- Pipeline PR #1 records the real adapter call path and uses the provenance label `chem-scitoolkit.CP2KInputBuilder.build_finite_system` for the generated input.
- PR #1 tests use injected/fake CST APIs; no actual upstream CP2K builder execution or output parser acceptance is documented in the PR evidence.
- The existence of this adapter call is not evidence that CST-1…CST-7 are completed in the chem-scitoolkit repository. Review and accept that repository's own PRs independently.

### BeiLong_HPC and UCAS_hpc

- Pipeline PR #1 already contains two Skill adapter mappings and contract tests. Preserve/reuse those mappings; do not build a duplicate scheduler framework.
- The current owner instruction in Pipeline PR #10 (comment `7242359465`) sets the responsibility boundary for the next route: Pipeline prepares/validates CP2K input, geometry and task manifest; the existing HPC Skills own remote module/version checks, submission scripts, scheduler submission and monitoring.
- No credentials, private cluster paths, account identifiers or host settings are recorded here. No SSH/SCP or Slurm task was launched.

## Pipeline PR evidence (not upstream completion)

| Pipeline PR | Relevant contribution | What it does **not** prove |
|---|---|---|
| [#1 Real CP2K → HPC Skills → Data_analysis](https://github.com/Tuzhidingdong/Computation--pipeline/pull/1) | Real adapter implementation and mocked/injected API tests | Live CST/DA/HPC, CP2K execution or upstream CST/DA remediation |
| [#5 Project orchestration](https://github.com/Tuzhidingdong/Computation--pipeline/pull/5) | Mock Project Run / Artifact / Analysis Run / Evidence Package flow | Actual Data_analysis database/API registration |
| [#6 Scientific Planning integration](https://github.com/Tuzhidingdong/Computation--pipeline/pull/6) | Planning Core plus synthetic Mock closed-loop tests | Real scheduler, real Data_analysis or scientific result |
| [#7 Structure plugins](https://github.com/Tuzhidingdong/Computation--pipeline/pull/7) | Actual Packmol and ASE IDPP plugin tests with their local executables/libraries | ProjectPipeline/ModelRecipe integration or upstream DA/CST acceptance |
| [#9/#10 Scientific Reasoning](https://github.com/Tuzhidingdong/Computation--pipeline/pull/9) / [#10](https://github.com/Tuzhidingdong/Computation--pipeline/pull/10) | Synthetic Dossier/decision/child Run lifecycle and Data_analysis adapter contract | Real pinned Data_analysis post-fix pass or a real approved host assessor |

## Required closure evidence

1. **CST:** identify the exact upstream commit/PR for each CST-1…CST-7; run focused tests against the real installed package / supported API, and retain the exact CP2K version, inputs, outputs and parse/QC artifacts. Do not count a Pipeline fake adapter as upstream acceptance.
2. **Data_analysis:** execute the integration test against the exact approved Data_analysis PR #11 SHA after the `package_id` correction; retain real Artifact IDs, SHA values, parent links, Analysis Run and Evidence Package references, Dossier and child Run results.
3. **HPC:** use the two existing Skills and owner-controlled configuration. A separate live preflight may be recorded only when explicitly authorised; this tracker does not authorise job submission.
4. **Cross-repository contract:** retain both hosted mock evidence and local real API evidence as separate status fields; never promote a skipped test or synthetic Artifact to a real pass.

## Safety and change policy

- This is a tracker, not evidence that the upstream remediation has been completed.
- The two HPC Skill repositories are private. Do not publish cluster-specific connection, path, account or host configuration.
- No production DFT/HPC job is authorised by this document.
- Upstream PRs require owner review; do not merge automatically.
- Keep Pipeline orchestration, CST utilities, Data_analysis Artifact custody and cluster-specific Skill operations within their respective ownership boundaries.
