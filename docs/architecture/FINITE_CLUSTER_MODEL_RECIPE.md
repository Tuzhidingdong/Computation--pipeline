# Finite-cluster ModelRecipe contract

The formal `ModelRecipe.model_type` enum accepts `FINITE_CLUSTER`. The Planner normalizes the explicit high-level aliases `CLUSTER`, `METAL_CLUSTER`, `FINITE_METAL_CLUSTER`, `ATOM_CLUSTER`, and `FINITE_ATOM_CLUSTER` to that canonical model type.

## Current route status

The current Pipeline baseline does not register a high-level finite-cluster structure Builder. Until Task 3 publishes and registers a verified callable API and its exact parameter contract, the Planner returns:

- top-level status: `TOOL_UNAVAILABLE`;
- a schema-valid `ModelRecipe` with `model_type: FINITE_CLUSTER` and `status: BLOCKED`;
- an empty `construction_steps` list and a `FINITE_CLUSTER_BUILDER_UNAVAILABLE` gap.

The Planner does not invent an `operation_id`, pass guessed Builder parameters, select a morphology/alloy ordering, or substitute the v4.1 explicit-atom-graph Builder. That v4.1 path requires a complete explicit ModelSpec/atom graph and is not a high-level cluster constructor.

## Required follow-up when Task 3 is ready

Task 2 must align only to Task 3's verified public route: exact registered `operation_id`, capability/route mapping, accepted parameter names and required inputs, tool/API version and license, plus the route's actual output boundary. Multiple evidence-backed scientific choices remain DecisionRecord proposals; missing choices remain blocked and must not be filled with tool defaults. A generated isolated metal cluster is only an intermediate geometry unless the support geometry and assembly route are also source-backed and available.

This schema extension does not mean a finite-cluster Builder is available, and it does not establish any real CORR cluster geometry or scientific choice.
