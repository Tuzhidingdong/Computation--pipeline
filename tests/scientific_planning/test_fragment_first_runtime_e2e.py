from __future__ import annotations

"""Public-safe end-to-end acceptance for the real fragment-first provider chain.

The only synthetic component is a deterministic harmonic ASE Calculator used to
prove the MinimaHopping orchestration contract. It is not a production method,
energy model, or scientific result.
"""

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path

import pytest

pytest.importorskip("ase")
pytest.importorskip("stk")
pytest.importorskip("networkx")

from ase.calculators.calculator import Calculator, all_changes
from ase.io import read

from pipeline_contracts.scientific_planning.candidate_resolver import canonical_sha256
from pipeline_contracts.scientific_planning.fragment_first_runtime import OUTPUTS
from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY
from pipeline_contracts.scientific_planning.semantic_component_plan import validate_component_plan
from pipeline_contracts.scientific_planning.structure_sources.cod import CODClient, HTTPResponse


COD_ID = "12345"
INTENT_EVIDENCE_ID = "synthetic-e2e-intent"
DECISION_ID = "synthetic-e2e-fragment-map"
INTENT_SHA = "a" * 64
CIF_BYTES = b"""data_synthetic_cu_sn_bridged_chelate
_chemical_name_systematic 'Synthetic Cu Sn bridged bidentate coordination fixture'
_chemical_formula_sum 'C6 N4 Cu Sn'
_cell_length_a 20
_cell_length_b 20
_cell_length_c 20
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
_space_group_name_H-M_alt 'P 1'
_space_group_IT_number 1
loop_
_space_group_symop_operation_xyz
'x,y,z'
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
Cu1 Cu 0.35 0.50 0.50 1
Sn1 Sn 0.65 0.50 0.50 1
N1 N 0.35 0.40 0.50 1
C1 C 0.425 0.375 0.50 1
C2 C 0.50 0.375 0.50 1
C3 C 0.575 0.375 0.50 1
N2 N 0.65 0.40 0.50 1
N3 N 0.35 0.60 0.50 1
C4 C 0.425 0.625 0.50 1
C5 C 0.50 0.625 0.50 1
C6 C 0.575 0.625 0.50 1
N4 N 0.65 0.60 0.50 1
loop_
_geom_bond_atom_site_label_1
_geom_bond_atom_site_label_2
_geom_bond_distance
_geom_bond_site_symmetry_1
_geom_bond_site_symmetry_2
_geom_bond_type
N1 C1 1.58 . . SING
C1 C2 1.50 . . SING
C2 C3 1.50 . . SING
C3 N2 1.58 . . SING
N3 C4 1.58 . . SING
C4 C5 1.50 . . SING
C5 C6 1.50 . . SING
C6 N4 1.58 . . SING
"""


class FixtureCODTransport:
    """Return a single synthetic COD metadata row and its exact CIF bytes."""

    def __init__(self):
        self.calls = []

    def get(self, url, *, timeout, headers):
        self.calls.append(url)
        if "/result?" in url:
            body = json.dumps([{
                "file": COD_ID,
                "formula": "C6 N4 Cu Sn",
                "text": "synthetic Cu Sn bidentate bridge",
            }]).encode("utf-8")
        elif url.rstrip("/").endswith(f"/{COD_ID}.cif"):
            body = CIF_BYTES
        else:
            raise AssertionError(f"unexpected fixture transport URL: {url}")
        return HTTPResponse(
            status_code=200,
            content=body,
            headers={},
            url=url,
        )


class SyntheticHarmonicCalculator(Calculator):
    """A test-only force provider centered on one immutable placement seed."""

    implemented_properties = ["energy", "forces"]

    def __init__(self, reference_positions, force_constant=2.0):
        super().__init__()
        self.reference_positions = reference_positions.copy()
        self.force_constant = float(force_constant)

    def calculate(self, atoms=None, properties=("energy",), system_changes=all_changes):
        super().calculate(atoms, properties, system_changes)
        displacement = self.atoms.positions - self.reference_positions
        self.results["energy"] = float(
            0.5 * self.force_constant * (displacement * displacement).sum()
        )
        self.results["forces"] = -self.force_constant * displacement


def _plan() -> dict:
    evidence = {
        "evidence_id": INTENT_EVIDENCE_ID,
        "source_type": "document",
        "source_uri": "fixture://issue-200/approved-intake",
        "source_sha256": INTENT_SHA,
        "locator": {"kind": "fixture", "value": "synthetic-e2e-intent"},
        "scope": "SYNTHETIC_TEST_ONLY",
        "notes": "Public-safe synthetic role and topology intent; not experimental evidence.",
    }
    topology_intent = (
        "A Cu/Sn binuclear coordination core bridged by two bidentate "
        "N-C-C-C-N ligand fragments; exact source atom labels and edges "
        "are selected separately by an approved DecisionRecord."
    )
    plan = {
        "schema_version": "component_plan/1.0.0",
        "plan_id": "component-plan-0123456789abcdef01234567",
        "plan_sha256": "",
        "status": "PLANNED_UNAPPROVED",
        "target": {
            "target_id": "synthetic-cu-sn-bridge",
            "name": "Synthetic Cu/Sn bridged bidentate complex",
            "role": "coordination complex source-discovery fixture",
        },
        "model_family": "COORDINATION_COMPLEX",
        "scientific_role": "Exercise source-backed fragment discovery and assembly",
        "composition": {"Cu": 1, "Sn": 1, "C": 6, "N": 4},
        "component_roles": [
            {
                "role": "metal centres",
                "description": "Cu and Sn metal-centre source fragments",
                "evidence_ids": [INTENT_EVIDENCE_ID],
            },
            {
                "role": "bridging bidentate ligand",
                "description": "N-C-C-C-N source-connected ligand fragment with two N donor sites",
                "evidence_ids": [INTENT_EVIDENCE_ID],
            },
        ],
        "topology_intent": topology_intent,
        "allowed_operation_intents": [
            "discover_standard_structure_sources",
            "resolve_source_artifacts",
            "extract_source_fragments",
            "assemble_fragment_topology",
            "generate_multi_start_configurations",
            "audit_declared_invariants",
            "run_constrained_global_exploration",
            "optimize_local_geometry",
            "validate_candidate_geometry",
            "validate_candidate_topology",
            "cluster_topology_consistent_candidates",
            "package_review_candidates",
        ],
        "candidate_requests": [],
        "source_facts": [],
        "policy_choices": [],
        "constraints": [],
        "parameter_sources": [{
            "parameter_path": "topology_intent",
            "source_kind": "EVIDENCE_REF",
            "source_ref": INTENT_EVIDENCE_ID,
            "source_sha256": INTENT_SHA,
            "value_sha256": canonical_sha256(topology_intent),
        }],
        "uncertainty_slots": [],
        "decision_record_refs": [DECISION_ID],
        "source_evidence_refs": [evidence],
        "source_artifact_refs": [],
        "provenance": {
            "project_id": "synthetic-issue-200",
            "project_run_id": "synthetic-issue-200-e2e",
            "manifest_sha256": "b" * 64,
            "frozen_docx_sha256": "c" * 64,
            "profile_sha256": "d" * 64,
            "inventory_sha256": "e" * 64,
            "selection_sha256": "f" * 64,
            "input_context_sha256": "1" * 64,
            "compiler": "pipeline.semantic_component_plan/1.0.0",
        },
    }
    plan["plan_sha256"] = canonical_sha256({
        key: value for key, value in plan.items() if key != "plan_sha256"
    })
    validate_component_plan(plan)
    return plan


def _approved_fragment_map(plan: dict) -> dict:
    cif_sha = hashlib.sha256(CIF_BYTES).hexdigest()
    fragments = [
        {
            "fragment_id": "cu",
            "role": "metal",
            "source_atom_labels": ["Cu1"],
            "metal_anchor_atom_label": "Cu1",
            "evidence_ids": [INTENT_EVIDENCE_ID],
        },
        {
            "fragment_id": "sn",
            "role": "metal",
            "source_atom_labels": ["Sn1"],
            "metal_anchor_atom_label": "Sn1",
            "evidence_ids": [INTENT_EVIDENCE_ID],
        },
        {
            "fragment_id": "ligand-a",
            "role": "ligand",
            "source_atom_labels": ["N1", "C1", "C2", "C3", "N2"],
            "donor_atom_labels": ["N1", "N2"],
            "evidence_ids": [INTENT_EVIDENCE_ID],
        },
        {
            "fragment_id": "ligand-b",
            "role": "ligand",
            "source_atom_labels": ["N3", "C4", "C5", "C6", "N4"],
            "donor_atom_labels": ["N3", "N4"],
            "evidence_ids": [INTENT_EVIDENCE_ID],
        },
    ]
    edges = []
    for ligand_id, left, right in (
        ("ligand-a", "N1", "N2"),
        ("ligand-b", "N3", "N4"),
    ):
        edges.extend([
            {
                "metal_fragment_id": "cu",
                "metal_atom_label": "Cu1",
                "ligand_fragment_id": ligand_id,
                "ligand_atom_label": left,
                "distance_range_angstrom": [1.5, 2.6],
                "evidence_ids": [INTENT_EVIDENCE_ID],
            },
            {
                "metal_fragment_id": "sn",
                "metal_atom_label": "Sn1",
                "ligand_fragment_id": ligand_id,
                "ligand_atom_label": right,
                "distance_range_angstrom": [1.5, 2.6],
                "evidence_ids": [INTENT_EVIDENCE_ID],
            },
        ])
    return {
        "decision_id": DECISION_ID,
        "subject": "fragment_role_atom_mapping",
        "selection_mode": "A_EVIDENCE_OR_APPROVED_FACT",
        "status": "APPROVED_BY_USER",
        "selected_value": {
            "cod_id": COD_ID,
            "source_sha256": cif_sha,
            "fragments": fragments,
            "coordination_edges": edges,
            "excluded_source_atom_labels": [],
            "random_seed": 20261201,
            "internal_bond_distance_tolerance_angstrom": 0.30,
        },
        "source_evidence_refs": [deepcopy(plan["source_evidence_refs"][0])],
        "applicable_scope": f"COD {COD_ID} CIF SHA-256 {cif_sha}",
        "candidates": [],
        "excluded_candidates": [],
        "assumptions": [],
        "uncertainties": [],
        "requires_user_approval": False,
        "approval_ref": {
            "object_type": "SyntheticUserApproval",
            "object_id": "synthetic-e2e-approval",
            "schema_version": "1.0.0",
            "sha256": "2" * 64,
        },
    }


def _record_ref(result: dict, operation: str) -> dict:
    output_name = OUTPUTS[operation][0]
    output = result["outputs"][output_name]
    return {
        **output,
        "sha256": result["output_sha256"],
    }


def _invoke(operation: str, arguments: dict, output_dir: Path) -> tuple[dict, dict]:
    result = MODEL_PLUGIN_REGISTRY.invoke(operation, arguments, output_dir=output_dir)
    assert result.get("status") == "SUCCEEDED", (operation, result)
    return result, _record_ref(result, operation)


def _validate(operation: str, record: dict, output_dir: Path) -> None:
    result = MODEL_PLUGIN_REGISTRY.invoke(
        operation,
        {"output": record},
        output_dir=output_dir,
    )
    assert result.get("status") == "PASS", (operation, result)


def test_cod_to_unapproved_package_uses_real_fragment_first_providers(tmp_path, monkeypatch):
    plan = _plan()
    decision = _approved_fragment_map(plan)
    transport = FixtureCODTransport()
    monkeypatch.setattr(
        MODEL_PLUGIN_REGISTRY,
        "_cod_client_factory",
        lambda: CODClient(
            transport=transport,
            min_interval_seconds=0,
            max_retries=0,
            backoff_seconds=0,
            sleep=lambda _: None,
        ),
    )

    artifact_root = Path(
        os.environ.get("FRAGMENT_SEARCH_ARTIFACT_DIR", str(tmp_path))
    ).expanduser().resolve() / "fragment-first-full-e2e"
    artifact_root.mkdir(parents=True, exist_ok=False)

    discovered, discovered_ref = _invoke(
        "discover_standard_structure_sources",
        {
            "component_plan": plan,
            "max_records": 5,
            "max_cif_retrievals": 5,
            "_model_recipe": {"model_type": "COORDINATION_COMPLEX", "decision_records": [decision]},
        },
        artifact_root / "01-cod-discovery",
    )
    assert discovered["provider_id"] == "cod_source_discovery"
    assert len(transport.calls) == 3  # two role queries plus one CIF retrieval
    _validate("validate_source_evidence", discovered_ref, artifact_root / "01-validate-source")

    resolved, resolved_ref = _invoke(
        "resolve_source_artifacts",
        {"source_artifact_refs": discovered_ref},
        artifact_root / "02-source-resolver",
    )
    assert resolved["provider_id"] == "cod_ase_source_resolver"
    _validate("validate_source_structure_provenance", resolved_ref, artifact_root / "02-validate-resolver")

    extracted, extracted_ref = _invoke(
        "extract_source_fragments",
        {
            "resolved_sources": resolved_ref,
            "component_plan": plan,
            "approved_decision_records": [decision],
            "_model_recipe": {"model_type": "COORDINATION_COMPLEX", "decision_records": [decision]},
        },
        artifact_root / "03-fragment-extraction",
    )
    assert extracted["provider_id"] == "source_backed_fragment_extractor"
    extracted_payload = json.loads(Path(extracted_ref["path"]).read_text(encoding="utf-8"))
    assert extracted_payload["assigned_atom_count"] == 12
    assert extracted_payload["excluded_atom_labels"] == []
    _validate("validate_fragment_atom_provenance", extracted_ref, artifact_root / "03-validate-fragments")

    assembled, assembled_ref = _invoke(
        "assemble_fragment_topology",
        {"fragments": extracted_ref},
        artifact_root / "04-stk-assembly",
    )
    assert assembled["provider_id"] == "stk_source_backed_fragment_assembly"
    assembled_payload = json.loads(Path(assembled_ref["path"]).read_text(encoding="utf-8"))
    assert assembled_payload["provider_result"]["approval"]["scientific_approval"] is False
    _validate("validate_coordination_topology", assembled_ref, artifact_root / "04-validate-assembly")

    placements, placements_ref = _invoke(
        "generate_multi_start_configurations",
        {
            "assembled_seeds": assembled_ref,
            "placement_count": 4,
            "random_seed": 20261201,
            "minimum_nonbonded_distance_angstrom": 0.30,
        },
        artifact_root / "05-placement",
    )
    assert placements["provider_id"] == "stk_fragment_rigid_body_placement_seeds"
    placement_payload = json.loads(Path(placements_ref["path"]).read_text(encoding="utf-8"))
    assert placement_payload["accepted_placement_count"] >= 2
    _validate("validate_initial_placement_constraints", placements_ref, artifact_root / "05-validate-placement")

    audited, audit_ref = _invoke(
        "audit_declared_invariants",
        {"assembled_seeds": assembled_ref},
        artifact_root / "06-invariant-audit",
    )
    assert audited["provider_id"] == "structure_invariant_auditor"
    _validate("validate_invariant_contract", audit_ref, artifact_root / "06-validate-invariants")

    class_factory = lambda assessment: (
        SyntheticHarmonicCalculator(
            read(assessment["seed_structure_path"]).positions,
            force_constant=2.0,
        ),
        {
            "name": "SYNTHETIC_TEST_ONLY harmonic reference calculator",
            "version": "1.0.0",
            "parameters": {"force_constant_ev_per_angstrom2": 2.0},
            "parameters_sha256": canonical_sha256({"force_constant_ev_per_angstrom2": 2.0}),
            "scientific_use": "PROHIBITED; orchestration acceptance only",
        },
    )
    monkeypatch.setattr(MODEL_PLUGIN_REGISTRY, "_calculator_factory", class_factory)
    calculator_assessment = {
        "calculator_id": "synthetic-test-only-harmonic",
        "status": "VERIFIED",
        "domain_status": "VERIFIED",
        "force_support": True,
        "supported_model_families": ["COORDINATION_COMPLEX"],
        "supported_charges": [0],
        "supported_multiplicities": [1],
        "supported_elements": ["Cu", "Sn", "C", "N"],
        "scope_evidence_sha256": "3" * 64,
        "reference_comparison_sha256": "4" * 64,
        "reference_comparison_status": "PASSED",
        "method_fingerprint": {"method": "synthetic harmonic reference; test only"},
    }
    search_config = {
        "total_steps": 10,
        "random_seed": 20261201,
        "T0_kelvin": 1500.0,
        "Ediff0_ev": 1.0,
        "mdmin": 2,
        "fmax_ev_per_angstrom": 0.05,
        "minima_threshold_angstrom": 0.5,
        "hookean_force_constant_ev_per_angstrom2": 5.0,
        "minimum_nonbonded_distance_angstrom": 0.30,
        "cluster_rmsd_threshold_angstrom": 0.08,
        # Isolated coordination molecule: there is no support/slab atom to freeze.
        "fixed_atom_ids": [],
    }
    searched, searched_ref = _invoke(
        "run_constrained_global_exploration",
        {
            "placements": placements_ref,
            "invariant_contract": audit_ref,
            "calculator_assessment": calculator_assessment,
            "calculator_capability_ref": {
                "capability_id": "synthetic-test-only.harmonic",
                "provider_id": "synthetic-test-only-harmonic",
            },
            "electronic_state": {"charge": 0, "multiplicity": 1},
            "composition": {"Cu": 1, "Sn": 1, "C": 6, "N": 4},
            "search_config": search_config,
            "max_candidates": 4,
            "max_iterations": 10,
            "_model_recipe": {
                "model_type": "COORDINATION_COMPLEX",
                "electronic_state": {"charge": 0, "multiplicity": 1},
            },
        },
        artifact_root / "07-minima-hopping",
    )
    assert searched["provider_id"] == "ase_constrained_global_search"
    search_payload = json.loads(Path(searched_ref["path"]).read_text(encoding="utf-8"))
    assert search_payload["scientific_approval"] is False
    assert search_payload["candidate_structures"]
    _validate("validate_global_search_receipt", searched_ref, artifact_root / "07-validate-search")

    optimized, optimized_ref = _invoke(
        "optimize_local_geometry",
        {"exploration_candidates": searched_ref, "electronic_state": {"charge": 0, "multiplicity": 1}},
        artifact_root / "08-optimization-readback",
    )
    assert optimized["provider_id"] == "ase_minima_hopping_local_relaxation_readback"
    optimized_payload = json.loads(Path(optimized_ref["path"]).read_text(encoding="utf-8"))
    assert all(item["additional_local_optimization"] is False for item in optimized_payload["candidate_structures"])
    _validate("validate_optimization_receipt", optimized_ref, artifact_root / "08-validate-optimization")

    geometry, geometry_ref = _invoke(
        "validate_candidate_geometry",
        {"optimized_candidates": optimized_ref, "assembled_seeds": assembled_ref},
        artifact_root / "09-geometry-validation",
    )
    assert geometry["provider_id"] == "independent_geometry_validator"
    _validate("validate_geometry_report_lineage", geometry_ref, artifact_root / "09-validate-geometry")

    topology, topology_ref = _invoke(
        "validate_candidate_topology",
        {"optimized_candidates": optimized_ref, "assembled_seeds": assembled_ref},
        artifact_root / "10-topology-validation",
    )
    assert topology["provider_id"] == "independent_topology_validator"
    _validate("validate_topology_report_lineage", topology_ref, artifact_root / "10-validate-topology")

    clustered, clustered_ref = _invoke(
        "cluster_topology_consistent_candidates",
        {
            "optimized_candidates": optimized_ref,
            "geometry_reports": geometry_ref,
            "topology_reports": topology_ref,
        },
        artifact_root / "11-symmetry-clustering",
    )
    assert clustered["provider_id"] == "symmetry_aware_topology_candidate_clusterer"
    clustered_payload = json.loads(Path(clustered_ref["path"]).read_text(encoding="utf-8"))
    assert len(clustered_payload["retained_candidate_ids"]) >= 2
    assert len(clustered_payload["clusters"]) >= 2
    _validate("validate_cluster_provenance", clustered_ref, artifact_root / "11-validate-clusters")

    packaged, package_ref = _invoke(
        "package_review_candidates",
        {
            "candidate_clusters": clustered_ref,
            "_model_recipe": {"model_type": "COORDINATION_COMPLEX", "recipe_id": "synthetic-e2e"},
        },
        artifact_root / "12-unapproved-handoff",
    )
    assert packaged["provider_id"] == "unapproved_candidate_artifact_handoff_packager"
    package_payload = json.loads(Path(package_ref["path"]).read_text(encoding="utf-8"))
    package = package_payload["packages"][0]
    assert package["candidate_approval_status"] == "UNAPPROVED"
    assert package["artifact_registration"] == "NOT_PERFORMED"
    assert package["scientific_approval"] is False
    assert len(package["candidate_ids"]) >= 2
    _validate("validate_review_candidate_package", package_ref, artifact_root / "12-validate-package")

    evidence_report = {
        "classification": "SYNTHETIC_TEST_ONLY",
        "workflow": "COD -> resolver -> CIF fragment conversion -> STK assembly -> STK placements -> ASE MinimaHopping -> independent validators -> symmetry clustering -> unapproved handoff",
        "cod_ids": [COD_ID],
        "source_cif_sha256": hashlib.sha256(CIF_BYTES).hexdigest(),
        "fragment_count": len(extracted_payload["fragments"]),
        "source_atom_site_count": extracted_payload["source_atom_site_count"],
        "assigned_atom_count": extracted_payload["assigned_atom_count"],
        "accepted_placement_count": placement_payload["accepted_placement_count"],
        "validated_candidate_count": len(clustered_payload["retained_candidate_ids"]),
        "distinct_topology_cluster_count": len(clustered_payload["clusters"]),
        "candidate_ids": package["candidate_ids"],
        "scientific_approval": False,
        "artifact_registration": "NOT_PERFORMED",
        "calculator": "SYNTHETIC_TEST_ONLY; not a production physical calculator",
    }
    (artifact_root / "acceptance.json").write_text(
        json.dumps(evidence_report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
