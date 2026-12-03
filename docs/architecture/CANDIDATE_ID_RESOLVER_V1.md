# Bounded Candidate-ID Resolver v1.0.0

## Purpose and trust boundary

The resolver consumes an already-generated, bounded candidate inventory. It can return an advisory order over the supplied candidate IDs and structured reason codes. It cannot generate a candidate, edit candidate content, select a scientific hypothesis by model preference, or approve/freeze anything.

The only callable operation in policy v1.0.0 is `rank_candidate_ids`, exposed by `pipeline_contracts.scientific_planning.candidate_resolver.resolve_candidate_ids` and validated against `candidate_resolution_result/1.0.0`.

Provider output is restricted to a permutation of supplied candidate IDs, allow-listed reason codes and EvidenceRef IDs from the input. It cannot return candidate objects, atom IDs, bonds, donors, coordinates, charge/spin edits, provider IDs, scores, confidence values, approval flags or lifecycle mutations.

## Published upstream adapters

Issues #96 and #97 have published their ComponentPlan v1.0.0 and StructureCandidateSet v1.0.0 schemas. The Issue #90 integration adds `semantic_candidate_bridge.build_and_resolve_candidates`, which:

1. validates the ComponentPlan against its published schema and plan hash;
2. calls the existing deterministic `generate_structure_candidates` API with source-backed FragmentRecords and explicit candidate_space;
3. validates the resulting StructureCandidateSet against its published JSON Schema;
4. removes only the generator envelope fields from each candidate, recomputes the candidate content SHA-256 and adapts it to the resolver's normalized `{candidate_id, content, content_sha256}` record;
5. calls the existing resolver with the exact CandidateSet ID/hash, EvidenceRefs and already-approved DecisionRecords; and
6. returns proposed DecisionRecords and Builder requests as unapproved handoff data.

The resolver provenance now reports `COMPONENT_PLAN_V1_AND_STRUCTURE_CANDIDATE_SET_V1_ADAPTER`. The adapter is an in-process contract bridge, not a FragmentRecord extractor or Artifact custody service. Its caller must supply actual FragmentRecords whose source Artifact IDs/SHA-256 and EvidenceRefs are already validated against the ComponentPlan. It never invents atom IDs, bond graphs, donor atoms, anchors or coordinates.

## Policy v1.0.0

The strict policy object requires `policy_id`, `policy_version`, `allowed_operations` exactly [`rank_candidate_ids`], `model_ranking_enabled`, bounded `max_candidates` (1–128), `max_unresolved_slots` (1–32) and `timeout_seconds` (1–60). Candidate payloads are capped at 2 MiB.

The integration's default policy disables model ranking. A configured provider can be supplied only with an explicit policy enabling ranking; a missing or failing provider remains BLOCKED. An advisory ordering never becomes scientific approval or silently resolves uncertainty.

## Scientific ambiguity and lifecycle

Unresolved slots and topology alternatives remain explicit. A multi-candidate set without a narrower slot receives a generic candidate-selection DecisionRecord. The resolver returns proposed records with `AWAITING_USER_APPROVAL`, null selected value and null approval reference. It has no API that writes an approval, freezes a candidate or makes a blocked ModelRecipe executable.

The only accepted lifecycle is the existing Review → explicit Approval → Freeze path. All outputs remain unapproved.

## Hashes and provenance

Candidate content SHA-256 is recomputed before resolver input. The output records parent ComponentPlan and StructureCandidateSet IDs/hashes, every candidate content hash, policy hash, input/output hashes, optional provider-response hash, approved DecisionRecord IDs, resolver ID/version and lifecycle handoff. The candidate engine's set hash and source Artifact custody are preserved unchanged.

## Limitations retained by design

The deterministic candidate engine produces topology-only candidates; it does not create geometry, run local optimization, calculate energies, validate geometry/topology independently, or approve anything. The PR #84 Builder request is emitted only when its source, charge, multiplicity, protonation, atom-map and seed requirements are satisfied; a READY request is still only a request until the registered DAG executor invokes it.

The #90 runtime currently lacks a verified Manifest Artifact resolver/FragmentRecord extractor, independent Validator registrations and Data_analysis Artifact registration/read-back. The #91 calculator scope audit does not authorize energy ranking; local optimization is conditional on a scope-verified calculator and explicit fixed-topology inputs. Accordingly the DAG operation descriptors remain `PLANNABLE_ONLY` until the missing dependencies, applicability, platform and validators are evidenced. Synthetic tests validate contract wiring, not production chemistry.

## Test evidence

`tests/scientific_planning/test_candidate_resolver.py` validates resolver policy and output. `tests/scientific_planning/test_structure_candidates.py` validates atom mapping and topology enumeration with explicitly synthetic fixtures. The integration bridge test reuses those fixtures and is labelled as a contract test; it does not claim a real Manifest or experimental source run.
