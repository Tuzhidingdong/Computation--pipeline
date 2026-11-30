# Live COD CORR motif searches — Windows evidence report

Issue `Tuzhidingdong/Computation--pipeline#75` (tester-only). No Pipeline/Data_analysis source, test, tracked config, dependency pin or PR branch was modified. PR #72 remains Draft/open/unmerged. No CP2K/DFT/HPC/Slurm, no Artifact registration, no inferred molecular graph, donor IDs, paddlewheel topology, metal site, water axial site or coordinates from a formula.

## 0. Disposition

**All five formula searches completed successfully against the documented COD REST endpoint and returned zero records: genuine `NO_MATCH_FOUND` (not NETWORK_BLOCKED, not TRUNCATED).** One transient `WinError 10054` connection reset occurred on query 2; a bounded retry immediately returned HTTP 200 with an empty JSON array, so the final classification is genuine no-match with the transient error preserved. `search_corr_v41_motifs(...)` returned `overall_status = NO_MATCH_FOUND`, zero unique hits and zero CIF retrievals. No CIF evidence exists to preserve.

## 1. Exact checkout and environment

- Connector PR #72, branch `feat/cod-experimental-structure-source-20261130`, exact tested HEAD `fd93c41bd5d33c80016292b2379ff748a8c1cdd4`, disposable detached worktree, `git status --short` empty; no commit to that branch.
- `pipeline_contracts/scientific_planning/structure_sources/cod.py` SHA-256 recorded in `search_results.json`.
- Windows 10 Enterprise G build 19044; CPython 3.11.10; new clean venv `F:\cp2k practical\outputs\cp_issue75_20261130\venv311` (no existing environment changed).
- Dependencies from `requirements-cod-source.txt`: ASE 3.30.0. COD HTTP client itself uses Python standard library `urllib`. `pip check` clean for the installed set.
- Optional `mofstructure==0.1.9.1` analysis: **NOT RUN / TOOL_UNAVAILABLE** — `pip install` failed building dependency `pyzeo` (no wheel; build error). No existing environment was altered and no analysis was approximated.

## 2. Query outcomes (all five)

Endpoint verified: `https://www.crystallography.net/cod/result` with documented `format=json&formula=<URL-encoded formula>`; exact URLs are stored untruncated in `search_results.json` and `motifs_result.json`. COD REST documentation does not define server-side `page`/`offset`; the connector uses client-side slicing only and reports `truncated_at_client_limit=false` for every query.

| # | Target | Formula | HTTP | COD records returned | truncated | Classification |
|---|---|---|---:|---:|---|---|
| 1 | Cu-20 support motif | `C28 H20 Cu2 O20` | 200 | 0 | false | NO_MATCH_FOUND |
| 2 | Organic ligand composition | `C7 H5 O5` | 200 (after one transient reset) | 0 | false | NO_MATCH_FOUND |
| 3 | SnCu-20 support motif | `C28 H20 Cu O21 Sn` | 200 | 0 | false | NO_MATCH_FOUND |
| 4 | SnCu-20 ligand 1 | `C7 H5 O5` | 200 | 0 | false | NO_MATCH_FOUND |
| 5 | SnCu-20 ligand 2 | `C7 H4 O5` | 200 | 0 | false | NO_MATCH_FOUND |

- UTC timestamps, HTTP reason, raw response byte counts and response SHA-256 for each successful request are in `search_results.json`.
- Query 2 first attempt failed with `URLError: <urlopen error [WinError 10054] remote host forcibly closed an existing connection>`; retry attempt 1 at `2026-11-30T07:27:41Z` returned HTTP 200, 4-byte body `[]`, JSON parse OK, 0 records (`retry_query2.json`). This is transient network noise, not a blocked network and not a hit.
- No `HIT`, no `TRUNCATED`, no unresolved `NETWORK_BLOCKED` state remains after retry.
- `search_corr_v41_motifs()` independently issued the same five queries from the checked-in v4.1 profile and reported `overall_status=NO_MATCH_FOUND`, `entries=[]`, and `ligand_name_and_smarts_queries.status=SKIPPED_NOT_PRESENT_IN_DECLARED_SOURCE_EVIDENCE` (the profile declares ligand formulas but no name/atom graph/SMILES, so no substructure identity was inferred).

## 3. CIF retrieval and parsing

Retrieval cap was 30 CIFs; actual retrievals **0** because no query returned a COD ID. There are therefore no original CIF bytes, no CIF SHA-256/byte counts, no ASE-derived extxyz and no parse warnings to preserve. `artifacts/motifs/` contains no files; this is a consequence of zero hits, not a retrieval failure.

## 4. One-row-per-COD-hit assessment

No COD hits were returned, so this table is empty by evidence rather than omission:

| COD ID | Query | Formula compatibility | Disorder/occupancy | Support-motif vs ligand relevance | What cannot be concluded |
|---|---|---|---|---|---|
| — | — | — | — | — | No candidate existed; no exact-match claim is possible. |

The checked-in v4.1 profile has no reference CIF SHA or full atom graph; even if a formula-compatible hit had been returned, it could only be a `related_analogue`, never `exact_match`. Nothing was registered as a Data_analysis Artifact and no Artifact ID/SHA was fabricated.

## 5. Evidence files

- `REPORT.md`, `environment.json`
- `search_results.json` (five exact URLs, UTC timestamps, HTTP status, response hashes, full metadata rows, COD IDs), `retry_query2.json`, `motifs_result.json`
- `logs/run_cod.txt`, `logs/retry_query2.txt`, `logs/run_motifs.txt`, `logs/pip_cod_source.txt`, `logs/pip_mofstructure.txt`
- `scripts/run_cod.py`, `scripts/retry_query2.py`, `scripts/run_motifs.py`

## 6. Boundaries and conclusion

No scientific conclusion about Cu-20, SnCu-20, ligand identity, paddlewheel topology or axial water is drawn. No substitution of an analogue was made. The network-enabled Windows machine reached COD successfully; the absence of records is a genuine `NO_MATCH_FOUND`, not a failed-request inference. Evidence PR remains Draft/open/unmerged.
