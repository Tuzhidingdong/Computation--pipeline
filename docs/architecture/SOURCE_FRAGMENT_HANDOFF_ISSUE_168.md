# Issue 168 — Verified source Artifact to FragmentRecord handoff

## Purpose and ownership

This note specifies the narrow integration delivered by Issue 168. It joins the existing #104 Data_analysis custody adapter and #105 FragmentRecord extractor through one typed public entrypoint. It does not replace either implementation.

Owned files:
- \`pipeline_contracts/scientific_planning/structure_sources/source_fragment_handoff.py\`
- \`pipeline_contracts/scientific_planning/structure_sources/__init__.py\`
- \`tests/scientific_planning/structure_sources/test_source_fragment_handoff.py\`

The original #104 and #105 source-owned files are imported unchanged with their original commits preserved in the integration branch ancestry. No shared Planner, ProjectPipeline, ProjectLifecycle, CLI, provider, Builder, approval gate, or schema file is modified.

## Public API

The package exports:

\`\`\`python
from pipeline_contracts.scientific_planning.structure_sources import (
    FragmentExtractionRequest,
    ProjectRunContext,
    handoff_discovered_source_to_fragments,
)
\`\`\`

The entrypoint is:

\`\`\`python
handoff_discovered_source_to_fragments(
    discovery_entry,
    extraction_requests,
    *,
    component_plan,
    project_context,
    approved_decision_records=(),
    api=None,
    max_source_bytes=...,
    limits=None,
)
\`\`\`

Inputs are intentionally explicit:

1. \`discovery_entry\` is one item from \`search_corr_v41_discovery(..., output_dir=...)["entries"]\`. The \`output_dir\` is required so the original downloaded CIF bytes are retained by the existing COD discovery adapter. The entry must be \`FETCHED_AND_PARSED\`; rejected candidates are refused.
2. Each \`FragmentExtractionRequest\` names the discovery entry's external \`COD-CIF:<cod_id>\` source ID, its exact COD EvidenceRef candidate ID, a stable fragment ID, a role and exactly one explicit atom-selection form. The handoff remaps the external source ID to the real Data_analysis Artifact ID only after registration and read-back.
3. \`component_plan\` is the existing \`component_plan/1.0.0\`, \`PLANNED_UNAPPROVED\` object with a valid canonical hash. The handoff clones it, adds the real Artifact ID/SHA and matching EvidenceRef, and recomputes its hash. The source ComponentPlan object supplied by the caller is not mutated.
4. \`project_context\` is the owning \`ProjectRunContext\`. The normal production path leaves \`api=None\`, causing the pinned \`production_data_analysis_api()\` binding to verify and use the official Data_analysis API. \`api\` is injectable for clearly marked test shims only.

Example selection:

\`\`\`python
entry = next(
    item for item in discovery_result["entries"]
    if item.get("cif_retrieval_status") == "FETCHED_AND_PARSED"
    and item.get("match_class") != "rejected_candidate"
)
external_id = entry["source_record"]["raw_cif_artifact"]["artifact_id"]
evidence_id = entry["source_record"]["evidence_ref_candidate"]["evidence_id"]

requests = [
    FragmentExtractionRequest(
        artifact_id=external_id,
        fragment_id="owner-named-fragment",
        role="ligand",
        evidence_ref_id=evidence_id,
        source_atom_ids=("source-label-1", "source-label-2"),
    )
]
handoff = handoff_discovered_source_to_fragments(
    entry,
    requests,
    component_plan=component_plan,
    project_context=project_run_context,
)
\`\`\`

The example labels are placeholders, not atom-selection recommendations. Callers must supply source-supported atom labels/IDs or an allowed explicit selection rule. Donor atom IDs require their own provenance. Metal anchor IDs require their own provenance. The handoff never invents either.

## Custody and parser flow

The entrypoint performs the following sequence:

1. Validates COD source record identity, original URI, retrieval receipt, format, license, EvidenceRef candidate, raw-byte SHA-256 and byte count against the discovery result.
2. Reads only the discovery adapter's retained original raw CIF. It never registers ASE's parsed structure or a derived extxyz file as the original source.
3. Calls the existing \`register_source_bytes\` adapter. That adapter stages the exact bytes and invokes the public Data_analysis \`register_inputs\` API.
4. Reopens the returned Artifact ID with \`read_verified_source_artifact\`. The handoff independently checks that returned bytes, SHA-256 and byte size exactly match the discovery source. The Artifact identity is the Data_analysis Artifact ID plus its source-byte SHA, not a caller-supplied path.
5. Adds the actual Artifact ref and Artifact-bound EvidenceRef to a cloned ComponentPlan, then passes the typed verified source and remapped explicit requests to the existing \`extract_fragment_records\`.
6. Returns both the full in-memory objects for the caller and a redacted \`to_dict()\` receipt. The receipt excludes local paths, source bytes, full atom rows and full ComponentPlan/Manifest bodies.

The Project Run custody adapter remains the source of truth for Artifact IDs, source descriptors, sidecar checksums and EvidenceRef creation. The extractor remains the source of truth for parsing and the \`fragment_record/1.0.0\` contract.

## Existing ModelRecipe / FINITE_CLUSTER call-site contract

The handoff does not alter the shared ModelRecipe Planner. Its \`model_recipe_projection\` contains:

- \`source_artifact_refs\`: the real Data_analysis ObjectRef emitted by the custody adapter.
- \`evidence_refs\`: the Artifact-bound EvidenceRef emitted by the custody adapter.
- \`fragment_records\`: the extractor's FragmentRecords, unchanged.

The lifecycle integration lane should merge the first two collections into the existing Manifest planning input (deduplicating only exact identical refs and failing on identity conflicts), then pass the records through the existing planner parameter:

\`\`\`python
projection = handoff.model_recipe_projection
planning_input = dict(existing_manifest_planning_input)
planning_input["source_artifact_refs"] = [
    *(planning_input.get("source_artifact_refs") or []),
    *projection["source_artifact_refs"],
]
planning_input["evidence_refs"] = [
    *(planning_input.get("evidence_refs") or []),
    *projection["evidence_refs"],
]
planning = plan_model_recipe_from_context(
    planning_input,
    fragment_records=projection["fragment_records"],
    # retain the caller's existing capability/decision/semantic arguments
)
\`\`\`

The Planner's existing \`source_artifact_refs\` / \`evidence_refs\` handling and \`fragment_records\` parameter remain unchanged. The lifecycle lane owns the actual call-site and must preserve the original Manifest, Profile, Inventory, Selection and ComponentPlan evidence. The handoff's cloned ComponentPlan is the extractor's verified source projection; its hash differs from the incoming ComponentPlan hash because the real Artifact and EvidenceRef are appended. Its existing \`plan_id\` and all pre-existing fields are retained.

This is a reference/provenance handoff, not a candidate or geometry selection. It does not add topology, atom bonds, donor/anchor claims, charge, spin, placements or coordinates. It does not invoke a Builder or create an approval.

## Fail-closed behavior

- A discovery entry not fetched and parsed, a rejected candidate, missing raw CIF bytes, unsafe source path, source URI/ID mismatch, invalid EvidenceRef candidate, wrong SHA or byte count is rejected before registration.
- Artifact read-back must resolve by the returned Data_analysis Artifact ID and exactly match the original bytes, SHA and size.
- The extractor validates the exact ComponentPlan Artifact/EvidenceRef bindings and caller-supplied atom selection and provenance.
- CIF without explicit source bond records remains \`connectivity_status=UNRESOLVED\`; the result is \`PARTIAL\` with \`FRAGMENT_GRAPH_UNRESOLVED\`. No distance-derived bonds are created.
- Ambiguous CIF disorder alternatives, missing/duplicate atom labels, unsupported format, invalid EvidenceRefs and unapproved donor/anchor claims remain blocked by the existing extractor.
- A COD result classified as an analogue/composition candidate remains marked as requiring a separate owner decision before substitution. The handoff does not approve or reinterpret the COD match class.

## Validation boundary

The new cross-module test calls the same public \`handoff_discovered_source_to_fragments\` entrypoint and uses a file-backed injected API shim explicitly marked \`SYNTHETIC_TEST\`. It proves the module-to-module contract, exact bytes/read-back, Artifact ID remapping, EvidenceRef projection, atom-order preservation, unresolved CIF connectivity and fail-closed SHA validation. It is not real Artifact custody acceptance.

The separate real Data_analysis custody test from #104 remains distinct. The existing hosted contract workflow intentionally runs it with \`PIPELINE_DATA_ANALYSIS_SOURCE_ROOT=""\` and reports the pinned real-API environment as unavailable; do not relabel a synthetic run as real acceptance. When the pinned Data_analysis checkout is available, run that real test using its documented environment configuration before claiming real custody acceptance.

Focused commands:

\`\`\`bash
python -m pytest -q \\
  tests/scientific_planning/structure_sources/test_source_fragment_handoff.py \\
  tests/scientific_planning/structure_sources/test_artifact_custody.py \\
  tests/scientific_planning/structure_sources/test_fragment_extractor.py
python -m compileall -q \\
  pipeline_contracts/scientific_planning/structure_sources \\
  tests/scientific_planning/structure_sources
\`\`\`

No CORR private data, private TOML, local project paths, Manifest bodies, calculators, energy ranking, CP2K, HPC/Slurm, Approval or Freeze are part of this handoff.


## Frozen task base and live parent snapshot

The integration branch was created from the Issue 168 frozen task base
`b06621fda3ba43f0ea53b0e09435988fb1efbab8`. The downstream Draft PR targets
`feat/owner-intake-finite-cluster-bridge-20261201`. At the latest synchronization
recorded for this PR, that parent branch was at
`6d3e3a679d1fdc17db6ed56af78e9facdb2b3e46`, thirteen commits ahead of the frozen
task base. The latest completed CI run for this handoff was evaluated against
the prior parent snapshot `8cbbb391722b04ec3a1bf4b04cd3970cfbb9044d`; the newer
parent-only commits have not been represented as validated by those results. Parent-line changes remain on the parent branch; this branch keeps
the pinned Issue 168 starting point and imports only the exact #104/#105
source-owned commits listed in the PR ancestry. Refreshing the PR base does not
rewrite or rebase this branch's task history.
