# ACAT ordering hardening — Lane I QA record

**Branch:** `fix/acat-ordering-resource-bounds-20261130`  
**Base:** Lane H `integration/manifest-acat-ordering-handoff-20261130` at `96893deb504d9055847ed340714f142ba1b66bff`  
**Target:** Lane H branch / PR #48  
**Scope:** ACAT ordering implementation, its dedicated tests, and this report only.

## Changes

### 1. Deduplication semantics are accurately named

The adapter uses ACAT 2.0.3's `WLGraphComparator` on independent trajectory-frame snapshots. This is **WL-equivalent deduplication** based on the Weisfeiler–Lehman subtree kernel. It is not an exact graph-isomorphism proof and does not establish exhaustive enumeration of every non-isomorphic graph.

The adapter continues to enumerate deterministically with `unique=False` because ACAT 2.0.3's `unique=True` path retains aliases to a mutable `Atoms` object. WL-equivalent filtering is then applied to independent frames.

### 2. Fail-closed resource preflight occurs before ACAT generation

After validating the SHA-bound seed, exact integer composition, fixed sites and eligible-site counts, the adapter estimates the resource envelope **before constructing the ACAT generator or creating its temporary directory/trajectory**.

The assignment bound treats every eligible site as an independent singleton. Its multinomial count is a conservative upper bound on the number of assignments after ACAT groups symmetry-equivalent sites. The bounded-binomial implementation saturates at the configured ceiling instead of constructing arbitrarily large intermediate integers.

| Guard | Bound |
|---|---:|
| Exact-site assignment upper bound | 100,000 |
| Raw trajectory frames | `min(max_candidates, assignment_upper_bound, 500)` |
| Estimated trajectory bytes/frame | 4 KiB + 512 bytes × seed atom count |
| Temporary trajectory hard budget | 64 MiB |
| Estimated retained-memory bytes/frame | 16 KiB + 2 KiB × atom count + 64 bytes × atom-count² |
| Estimated working-memory hard budget | 128 MiB |

All arithmetic uses Python integers. If the assignment, trajectory or memory estimate exceeds a hard bound, the function returns `NEEDS_DECISION` before the ACAT generator constructor is called and before a trajectory work directory is created.

The singleton-site assignment bound is intentionally conservative. A highly symmetric structure may be rejected even where its post-grouping ACAT assignment space would be smaller; this is a safe resource boundary, not a claim that the physical structure is intrinsically unsupported.

### 3. `max_candidates` now bounds generation, not just retained results

After ACAT exposes its symmetry groups, the actual group-assignment count is calculated and the generator is called with:

```python
max_gen = min(preflight_frame_limit, actual_group_assignment_count)
```

Thus the trajectory writer is bounded at generation time. The adapter also rejects a trajectory that contains more frames than this bound. WL-equivalent filtering can return fewer than `max_candidates` results, but the generator can no longer write the full assignment space and truncate only after the fact.

### 4. Cleanup and scientific boundaries

Temporary ACAT trajectory files remain under a `try/finally` cleanup path, including generator exceptions. The optional ACAT 2.0.3 dependency and public `SymmetricClusterOrderingGenerator` API are unchanged. Exact integer composition, fixed/eligible sites, original atom identities, coordinates, cell and PBC validation remain in place.

This lane does not construct seed geometry, relax structures, rank candidates by energy, register Data_analysis Artifacts, approve models, or execute CORR/DFT/CP2K/HPC calculations. Outputs remain synthetic or source-seed-derived ordering candidates for review.

## Focused regression coverage added

- Small Ni6/Pt3 synthetic case accepts the preflight and proves a four-frame `max_gen` cap.
- Large balanced composition saturates the assignment upper bound without an unbounded integer.
- Large 120-site case exceeds the working-memory estimate and proves the ACAT generator and temp-directory creation are not called.
- Large assignment-space case fails closed even when `max_candidates=1`.
- Generator exception path removes its temporary directory.
- Actual ACAT integration asserts the WL-equivalent label and the explicit non-exact-isomorphism disclaimer.

## Verification status

Implementation and regression tests are committed on the Lane I branch. The required focused ACAT tests, full repository `pytest`, `compileall`, and hosted Actions must still be run against the exact final PR HEAD before this lane can be accepted. Hosted success is not a substitute for the exact-HEAD test totals or for any separate local real-upstream acceptance.

No merge is authorized by this report. PR #48, PR #32, PR #37 and `main` remain outside this lane's write scope.

## Upstream API references

- ACAT 2.0.3 ordering API and `run(max_gen=...)`: https://asm-dtu.gitlab.io/acat/build.html
- ACAT 2.0.3 `WLGraphComparator` / Weisfeiler–Lehman subtree kernel: https://asm-dtu.gitlab.io/acat/ga.html
- ACAT package and version metadata: https://pypi.org/project/acat/2.0.3/
