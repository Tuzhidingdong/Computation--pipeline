# Issue 166 — Owner Intake to FINITE_CLUSTER acceptance

This runbook is for a tester using a private working copy. Keep Owner Intake TOML, generated Manifest, evidence text, local paths, and runtime logs local; do not attach them to a public issue or PR.

## 1. Compile the exact Owner Intake TOML

From the Pipeline repository root:

```powershell
python -m pipeline_contracts.cli compile-v41-intake "<private-path>\owner_intake.toml" --output "<private-run-path>\manifest.json"
```

A syntactically valid partial Intake may compile with `NEEDS_REVIEW`. That is not approval and does not mean the model is buildable. Confirm the output identifies `source_type=owner_intake`; the compiler retains the exact TOML filename and SHA-256 in the Manifest.

## 2. Create the Project Run and build Inventory

Use the existing Owner Intake compiler and ProjectPipeline API. Do not rename the source file after compilation.

```python
from pathlib import Path
from projects.corr_dft_v4_1.intake_compiler import compile_v41_intake
from pipeline_contracts.project_pipeline import ProjectPipeline

intake = Path(r"<private-path>\owner_intake.toml")
compilation = compile_v41_intake(intake)
pipeline = ProjectPipeline(
    r"<private-run-path>\workflow.sqlite",
    r"<private-run-path>\runs",
)
started = pipeline.start_from_compilation(
    intake,
    project_id="corr_dft_v4_1",
    compilation=compilation,
    compiler="corr_dft_v4_1_intake",
)
run_id = started["project_run_id"]
inventory_result = pipeline.build_structure_inventory(run_id)
inventory = inventory_result["inventory"]
print({
    "project_run_id": run_id,
    "target_count": inventory["target_count"],
    "inventory_sha256": inventory_result["inventory_sha256"],
    "source_type": inventory["provenance"]["source_type"],
    "frozen_docx_sha256": inventory["provenance"]["frozen_docx_sha256"],
})
```

For an Owner Intake Run, `source_type` must be `owner_intake` and `frozen_docx_sha256` must be `None`. The source TOML is retained in the run under `source_intake`. A historical run using `source_docx` is accepted only when the original TOML filename and byte SHA both match the Manifest.

## 3. Validate Selection and call the existing Planner

Selection is an explicit scope record only. Select the exact target IDs shown in the Inventory; do not silently use `ALL`. Then call the same ProjectPipeline planning entry point used by the integrated flow, which revalidates the Run's Inventory and Selection before invoking the FINITE_CLUSTER Planner.

```python
from pipeline_contracts.model_plugins.structure import plugin_routes
from pipeline_contracts.scientific_planning.planning_orchestrator import (
    prepare_manifest_model_planning,
)

# Fill this list only with target IDs explicitly reviewed by the owner.
selected_target_ids = ["<reviewed-cluster-target-id>"]
try:
    selection = pipeline.select_structure_targets(
        run_id,
        mode="SPECIFIED",
        target_ids=selected_target_ids,
        selected_by="<tester-or-owner>",
        rationale="Record reviewed execution scope; this is not scientific approval.",
        expected_inventory_sha256=inventory_result["inventory_sha256"],
    )
    assert selection["builder_invoked"] is False
    assert selection["artifact_registered"] is False

    planning = prepare_manifest_model_planning(
        pipeline,
        run_id,
        capability_routes=plugin_routes(),
    )
    planner = planning["model_recipe_planner_result"]
    candidate = planner.get("candidate_pipeline_result") or {}
    composition = candidate.get("composition_record") or {}
    print({
        "planner_status": planner.get("status"),
        "source_type": planner.get("provenance", {}).get("source_type"),
        "frozen_docx_sha256": planner.get("provenance", {}).get("frozen_docx_sha256"),
        "candidate_status": candidate.get("status"),
        "cluster_composition": composition.get("normalized_composition"),
        "candidate_selection": candidate.get("candidate_selection"),
        "execution_status": candidate.get("execution_status"),
        "geometry_status": candidate.get("geometry_status"),
        "scientific_approval": candidate.get("scientific_approval"),
        "artifact_registration": candidate.get("artifact_registration"),
        "evidence_gaps": planner.get("evidence_gaps", []),
        "implementation_gaps": planner.get("implementation_gaps", []),
    })
finally:
    pipeline.close()
```

The candidate set is a planning handoff, not a selected geometry or a generated structure. A successful handoff should still report `candidate_selection=NOT_SELECTED`, `execution_status=NOT_EXECUTED`, `geometry_status=NOT_GENERATED`, `scientific_approval=false`, and `artifact_registration=NOT_PERFORMED` until the separate review/approval/execution workflow is explicitly authorized.

Always preserve the emitted Planner status and its exact gaps. Do not fill gaps from the Profile overlay, system names, common lattice values, or guessed structure chemistry. A Cu13 claim is an isolated cluster-component formula; it does not define the complete Cu-20 supported model.

## 4. Inputs that still need owner/source evidence

For a finite-cluster route, verify the relevant cluster target and keep these independent:

- An explicit cluster-scoped formula/composition with its Owner Intake EvidenceRef. A complete system formula or Profile value is not a substitute.
- An explicitly supported shape and its shape-specific Builder parameters (for example, `number_of_shells` for an icosahedron, or `p/q/r` for a decahedron).
- A source-backed positive `lattice_constant_angstrom` and the phase/prototype context needed to establish that reference. A cached/ASE reference value is not automatically owner evidence.
- Explicit unary element identity for the current ASE Builder. Multi-element compositions remain blocked for unresolved alloy site ordering; do not infer atom occupancy.
- Any source-defined atom mapping, topology, charge/spin, donor/coordination, or coordinates required by the selected component/complete-model scope. The current generic catalog deliberately leaves object members pending where no authoritative member schema exists.

The versioned Builder descriptor 1.0.1 may supply its declared 15 Å-per-side vacuum padding as an `OPERATION_DEFAULT`. This is an operational default, not a scientific claim and not a lattice reference. Descriptor 1.0.0 remains available for replay of historical recipes.

## 5. Safe verification boundary

The Issue 166 synthetic conformance test is explicitly marked `SYNTHETIC_TEST_ONLY`, uses the registered descriptor and official `build_finite_metal_cluster` API, writes only under pytest's temporary directory, and checks the ASE extxyz read-back, atom count, and output SHA-256. It does not register an Artifact or create scientific approval.

Run the focused suite:

```powershell
python -m pytest -q tests/test_v41_intake_compiler.py
python -m pytest -q tests/skills/test_finite_cluster_construction_skill.py tests/model_plugins/structure/test_finite_cluster_operation_policy.py
```

Do not invoke production `generate_models`, Artifact registration, Approval/Freeze, Calculator, xTB/MACE, CP2K/DFT, HPC, or Slurm for this acceptance. Close the ProjectPipeline handle after inspection.