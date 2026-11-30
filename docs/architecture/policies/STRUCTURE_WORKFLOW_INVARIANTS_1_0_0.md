# Structure Workflow Invariants Policy 1.0.0

**Policy reference:** `pipeline.structure_workflow_invariants/1.0.0`  
**Scope:** software workflow invariants for source-backed fragment assembly and candidate generation.  
**Not a scientific approval:** this policy does not select a composition, parent structure, topology, ligand, donor atom, oxidation state, charge, spin state, calculator, or method.

This versioned repository policy is the only `APPROVED_POLICY` source currently accepted by the ModelRecipe DAG semantic validator.

## Required invariants

1. **Source atom identity:** fragment extraction and assembly must preserve the source Artifact ID, source SHA-256, source atom ID, and explicit mapping from source atom IDs to output atom IDs. A provider may add a new output atom ID only when its creation is explicitly recorded.
2. **Connectivity and coordination:** declared fragment-internal bonds and approved coordination edges must be represented explicitly. Rigid-body placement may not silently add, delete, or change a declared edge.
3. **Anchor and donor provenance:** each fragment connection must retain its source anchor/donor atom IDs and the approved connection relation. Missing or ambiguous anchors/donors block the operation.
4. **Placement provenance:** every rigid-body transform and discrete placement choice must have a stable identifier and reproducible parameters. Randomized exploration must record its seed.
5. **Bounded exploration:** multi-start and global-search operations must declare explicit candidate/iteration limits before execution. No unbounded search is permitted.
6. **Constraint preservation:** declared graph, internal-fragment geometry and fixed-site constraints must be checked at every search/optimization stage. Constraints may be relaxed only through an explicit approved DecisionRecord.
7. **Physical optimization:** global exploration and local geometry optimization require a calculator whose method, element coverage, license, runtime dependencies, and platform applicability are independently verified for the exact requested scope. A geometric placement score is not physical energy.
8. **Energy provenance:** energy values may be emitted or used for ranking only when the calculator identity/version, method fingerprint, charge/spin context, input geometry SHA, convergence status, units, and output SHA are recorded and validated.
9. **Independent validation:** candidate geometry and coordination topology are validated independently of Builder success. Failed or missing reports block the candidate package.
10. **Duplicate handling:** clustering must preserve all distinct topology-consistent candidates and record the graph-equivalence and geometry/RMSD thresholds used. No candidate is silently discarded.
11. **Approval separation:** generated candidates remain unapproved. Neither Planner, Builder, optimizer, validator, clustering, nor CI may mark a candidate human-approved or a ModelRecipe approved/frozen.

## Execution boundary

A ModelRecipe Planner may reference this policy and construct a blocked/plannable DAG. It does not execute these operations. The current integration branch must still provide concrete bounded limits, provider adapters, validators, per-step receipts, and a typed DAG executor before any operation can be marked executable.
