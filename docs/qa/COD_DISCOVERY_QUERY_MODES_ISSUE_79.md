# COD discovery query modes — Issue #79

Date: 2026-11-30  
Status: implementation and hosted live query evidence are tracked separately in this Draft PR.

## 1. Exact ancestry and isolation

- Repository: \`Tuzhidingdong/Computation--pipeline\`
- Required baseline (PR #37 integrated head): \`8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c\`
- Delivery branch: \`feat/cod-discovery-query-modes-issue79-20261130\`
- PR target: \`integration/manifest-prepared-input-handoff-20261130\`
- This branch starts at the required baseline SHA. It does not edit PR #72, #77, #78, PR #37 or main.

PR #72 remains a separate unmerged branch. Its COD connector, source parser, optional SBU adapter, dependency pins and focused tests are carried forward into this issue branch because they are absent from the required baseline. No write is made to PR #72.

## 2. Existing connector behavior retained

The carried-forward source connector preserves bounded HTTP timeout, retry/backoff and Retry-After handling, request pacing, User-Agent, response byte caps, COD ID validation, original CIF byte preservation and SHA-256, separately hashed ASE extxyz derivation, formula/cell/symmetry checks, original atom-site row provenance and normalized ASE occupancy/disorder metadata. Bibliographic fields and DOI values remain source-derived. The optional mofstructure adapter remains isolated and is not required for normal COD retrieval.

This issue adds explicit CIF retrieval receipts (UTC start/completion, HTTP status, resolved URL, byte count and SHA-256) without replacing the original-byte evidence. Raw CIF bytes are persisted before ASE parsing, so a genuine parser failure still leaves the exact source bytes and hash available for review.

## 3. Typed query model and bounded CORR v4.1 strategy

\`CODQuerySpec\` and \`CODDiscoveryClient\` support COD's documented \`el1...el8\`, \`nel1...nel4\`, \`strictmin\`, \`strictmax\`, \`formula\`, \`text\` and \`smarts\` modes.

The live discovery path intentionally does not repeat the five exact-formula searches from Issue #75. It runs these bounded exploratory modes:

| Query | Required elements | Excluded elements | Distinct-element range |
|---|---|---|---:|
| Cu-only, no H | Cu, C, O | Sn | 3 |
| Cu-only, with H | Cu, C, O, H | Sn | 4 |
| Cu/Sn, no H | Cu, Sn, C, O | none | 4 |
| Cu/Sn, with H | Cu, Sn, C, O, H | none | 5 |

Each query retains at most 40 result rows by default. Up to 20 unique CIF entries are retrieved across the complete query set. COD REST does not document offset/page parameters; server pagination is not fabricated. The result count is the deduplicated total in the endpoint response; local cap and response-byte cap outcomes are marked as truncated.

Formula matching remains a supported direct query mode but is not the only query mode and is excluded from this exploratory run.

## 4. Text and ligand SMARTS source-evidence gate

The frozen v4.1 \`project_profile.json\` at the required baseline provides the Cu-20 and SnCu-20 support motifs but has no validated ligand/common/systematic name, ligand SMILES, graph or SMARTS. Thus:
- text/bibliographic search is \`BLOCKED_NOT_ENOUGH_SOURCE_EVIDENCE\`;
- aromatic polyoxygenated ligand SMARTS search is \`BLOCKED_NOT_ENOUGH_SOURCE_EVIDENCE\`;
- the query implementation accepts source-backed name and SMARTS fields, and can convert explicitly sourced SMILES with RDKit if that optional library is available;
- no name, SMILES, graph, aromatic ring, donor atom or SMARTS is inferred from a formula.

The exact profile SHA-256 is stored in the machine-readable hosted report.

## 5. Candidate evidence and classification

Each fetched CIF is stored byte-for-byte before ASE parsing. The report preserves the declared CIF formula, ASE occupancy-derived composition and an explicit formula-consistency status. A mismatch or unparseable source formula tag no longer discards the otherwise parseable ASE structure: both compositions and the mismatch reason are retained, but the candidate is conservatively classified as rejected. An explicitly requested expected formula remains a fail-closed validation. The report also preserves unit-cell metrics, space-group metadata, source atom-site rows and occupancy, ASE occupancy/disorder views, available DOI/bibliographic metadata, raw CIF SHA-256 and parsed extxyz SHA-256. Cu/Sn local environments are summarized as generic periodic nearest-neighbour distances (the 3.2 Å nearby-O screen is a coarse discovery filter, not a bond definition). The descriptors do not infer coordination bonds, donor atoms or oxidation states.

Candidate labels are separate:
1. \`exact_structure_match\`: only when raw CIF SHA-256 equals an explicit target reference-CIF SHA-256.
2. \`chemically_related_analogue\`: a generic local metal/O distance screen passes with target metal and C/O elements present; it is a human-review signal, not a donor/topology assertion.
3. \`composition_only_candidate\`: normalized elemental stoichiometry matches a support motif, without CIF-reference or atom-graph proof.
4. \`rejected_candidate\`: parsed composition or the conservative local-environment screen does not meet the above conditions.

All non-exact candidates require human/scientific review before any substitution. Even an exact CIF-byte match does not automatically grant project approval.

## 6. Query result semantics

Every query records exact URL and parameters, UTC request/completion times, HTTP status, response URL/bytes, total and retained rows, COD IDs and truncation. The status is one of \`HITS_FOUND\`, \`TRUNCATED_WITH_HITS\`, \`TRUNCATED\`, \`NO_MATCH_FOUND\`, \`HTTP_ERROR\`, \`NETWORK_BLOCKED\` or \`QUERY_FAILED\`.

\`NO_MATCH_FOUND\` is possible only after a successful, untruncated response with zero rows. A response-byte cap is \`TRUNCATED\`; DNS/transport failure is \`NETWORK_BLOCKED\`; HTTP failures retain the HTTP status. None is rewritten as a no-hit outcome.

## 7. Hosted validation and evidence

- Original PR #72 synthetic HTTP/CIF and parser/disorder tests are carried forward unchanged.
- New focused tests validate typed filters, inclusion/exclusion, element-count intervals, formula/text/SMARTS modes, request metadata, network/HTTP/byte-cap distinctions, bounded query runs and the source-evidence gate.
- Existing hosted contract workflow runs the full repository tests and compileall.
- A dedicated live workflow runs the four bounded COD queries on GitHub-hosted Ubuntu and uploads a machine-readable report plus raw/derived CIF evidence files as the artifact \`cod-discovery-hosted-evidence\`.
- That report is labelled \`HOSTED_ACTIONS_EVIDENCE\` and is not a substitute for Issue #75's Windows live acceptance.

This source report does not invent hosted query outcomes or COD IDs. The live workflow artifact is the primary record of actual query outcomes, retrieval hashes and parse results; its run/artifact links are added to the PR once the run completes.

## 8. Boundaries

No synthetic coordinates, molecular graphs, donor identities, oxidation states or Artifact IDs are fabricated. No COD hit is promoted to CORR topology equivalence. No Artifact is registered, no structure is approved, and no CP2K/DFT/HPC/Slurm work is submitted. Keep this PR Draft/open/unmerged.
