from __future__ import annotations

import json
import importlib.util
import hashlib
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from pipeline_contracts.scientific_planning import construction_step_orchestrator as orchestrator
from pipeline_contracts.scientific_planning import model_recipe_dag_dispatch


EVIDENCE_SHA = "a" * 64
POLICY_SHA = "b" * 64
SOURCE_ATOM_IDS = ["src:Cu1", "src:N1", "src:C1"]


def _provenance():
    return {
        "source_record_id": "synthetic-source-record",
        "source_atom_ids": SOURCE_ATOM_IDS,
        "fragment_atom_ids": ["frag:1", "frag:2", "frag:3"],
        "source_to_fragment_atom_id_map": {
            "src:Cu1": "frag:1",
            "src:N1": "frag:2",
            "src:C1": "frag:3",
        },
        "donor_atom_ids": ["frag:2"],
        "topology_edges": [{"metal": "frag:1", "donor": "frag:2"}],
        "transform_ids": ["identity-transform"],
    }


def _descriptor(step, input_bindings, output_binding, *, calculator=False):
    inputs = []
    for binding in input_bindings:
        inputs.append({
            "input_name": binding["input_name"],
            "data_type": binding["data_type"],
            "accepted_data_types": [binding["data_type"]],
            "required": True,
        })
    output = {
        "output_name": output_binding["output_name"],
        "data_type": output_binding["data_type"],
        "format_id": output_binding["format_id"],
        "schema_version": output_binding["schema_version"],
        "validator_operation_id": output_binding["validator_operation_id"],
        "validator_status": "VERIFIED",
    }
    limits = {"max_candidates": 3, "max_iterations": 4, "max_steps": 20}
    operation = step["operation_id"]
    required_limit_fields = []
    if operation in {
        "generate_multi_start_configurations",
        "run_constrained_global_exploration",
        "optimize_local_geometry",
    }:
        required_limit_fields.append("max_candidates")
    if operation == "run_constrained_global_exploration":
        required_limit_fields.append("max_iterations")
    if operation == "optimize_local_geometry":
        required_limit_fields.append("max_steps")
    return {
        "capability_id": f"test.structure.{step['operation_id']}",
        "capability_version": "1.0.0",
        "operation_id": step["operation_id"],
        "operation_version": "1.0.0",
        "provider_id": f"test-provider.{step['operation_id']}",
        "integration_status": "VERIFIED",
        "execution_status": "VERIFIED",
        "applicability_status": "VERIFIED",
        "license_status": "VERIFIED",
        "source_evidence_status": "VERIFIED",
        "platform_applicability_status": "VERIFIED",
        "platforms": ["linux", "win32", "darwin"],
        "model_families": ["COORDINATION_COMPLEX"],
        "supported_elements": {"status": "VERIFIED", "elements": ["Cu", "Sn", "C", "H", "N", "O"]},
        "geometry_applicability_status": "VERIFIED",
        "geometry_types": ["DISCRETE_MOLECULAR"],
        "dependencies": [],
        "required_limit_fields": required_limit_fields,
        "limits": limits,
        "input_contract": inputs,
        "output_contract": [output],
        "requires_calculator_forces": calculator,
        "requires_convergence": calculator,
    }


def _calculator(status="VERIFIED", force_support=True):
    return {
        "calculator_id": "synthetic-test-calculator",
        "status": status,
        "domain_status": "VERIFIED" if status == "VERIFIED" else "NOT_VERIFIED",
        "force_support": force_support,
        "reference_comparison_status": "PASSED",
        "method_fingerprint": {"model": "test-only", "version": "1.0"},
        "supported_elements": ["Cu", "Sn", "C", "H", "N", "O"],
        "supported_model_families": ["COORDINATION_COMPLEX"],
        "supported_charges": [0],
        "supported_multiplicities": [1],
        "scope_evidence_sha256": "c" * 64,
        "reference_comparison_sha256": "d" * 64,
    }



class _ForceCalculator:
    implemented_properties = ("energy", "forces")
    def calculate(self, atoms=None, properties=None, system_changes=None):
        return None


class _EnergyOnlyCalculator:
    implemented_properties = ("energy",)
    def calculate(self, atoms=None, properties=None, system_changes=None):
        return None


def _calculator_bindings(calculator=None, scope_sha=None):
    assessment = _calculator()
    shared = {
        "calculator": calculator if calculator is not None else _ForceCalculator(),
        "calculator_id": assessment["calculator_id"],
        "method_fingerprint_sha256": orchestrator.canonical_sha256(assessment["method_fingerprint"]),
        "scope_fingerprint_sha256": scope_sha if scope_sha is not None else assessment["scope_evidence_sha256"],
        "reference_fingerprint_sha256": assessment["reference_comparison_sha256"],
    }
    return {"search": dict(shared), "optimize": dict(shared)}

def _make_fixture():
    stages = [
        ("extract", "extract_source_fragments", [], "fragments", "fragment_collection", "extract_source_fragments", False),
        ("assemble", "assemble_fragment_topology", ["extract"], "assembled_seeds", "structure_collection", "assemble_fragment_topology", False),
        ("multi", "generate_multi_start_configurations", ["assemble"], "placements", "placement_ensemble", "generate_multi_start_configurations", False),
        ("audit", "audit_declared_invariants", ["assemble"], "invariant_contract", "invariant_contract", "audit_declared_invariants", False),
        ("search", "run_constrained_global_exploration", ["multi", "audit"], "exploration_candidates", "structure_collection", "run_constrained_global_exploration", True),
        ("optimize", "optimize_local_geometry", ["search"], "optimized_candidates", "structure_collection", "optimize_local_geometry", True),
        ("geometry", "validate_candidate_geometry", ["optimize"], "geometry_reports", "validation_report_collection", "validate_candidate_geometry", False),
        ("topology", "validate_candidate_topology", ["optimize"], "topology_reports", "validation_report_collection", "validate_candidate_topology", False),
        ("cluster", "cluster_topology_consistent_candidates", ["optimize", "geometry", "topology"], "candidate_clusters", "candidate_cluster_collection", "cluster_topology_consistent_candidates", False),
        ("package", "package_review_candidates", ["cluster"], "review_packages", "review_candidate_package_collection", "package_review_candidates", False),
    ]
    steps = []
    descriptors = []
    for step_id, operation, dependencies, output_name, data_type, role, calculator in stages:
        input_bindings = []
        for dependency in dependencies:
            dep_output = next(item[3] for item in stages if item[0] == dependency)
            dep_type = next(item[4] for item in stages if item[0] == dependency)
            input_bindings.append({
                "binding_id": f"{step_id}-input-{dependency}",
                "input_name": f"input_from_{dependency}",
                "source_kind": "STEP_OUTPUT",
                "source_ref": f"{dependency}.{dep_output}",
                "data_type": dep_type,
                "expected_format_id": "json",
                "expected_schema_version": "1.0.0",
            })
        if step_id == "extract":
            input_bindings.append({
                "binding_id": "extract-evidence",
                "input_name": "source_evidence",
                "source_kind": "MANIFEST_EVIDENCE",
                "source_ref": "evidence-fixture",
                "data_type": "source_structure_reference",
                "expected_format_id": "json",
                "expected_schema_version": "1.0.0",
            })
        output_binding = {
            "output_name": output_name,
            "artifact_role": role,
            "data_type": data_type,
            "format_id": "json",
            "schema_version": "1.0.0",
            "validator_operation_id": f"validate_{operation}",
            "candidate_state": "REVIEW_READY" if step_id == "optimize" else "INTERMEDIATE",
            "provenance_requirements": (
                ["source_record_id", "source_atom_ids", "fragment_atom_ids",
                 "source_to_fragment_atom_id_map", "donor_atom_ids"]
                if step_id == "extract" else ["source_record_id"]
            ),
        }
        params = {}
        parameter_sources = []
        if step_id in {"multi", "search", "optimize"}:
            params = {"max_candidates": 3}
            if calculator:
                params["calculator_assessment"] = _calculator()
            if step_id == "search":
                params["max_iterations"] = 4
            if step_id == "optimize":
                params["max_steps"] = 20
            parameter_sources = [{
                "kind": "APPROVED_POLICY",
                "reference": "pipeline.test_execution_limits/1.0.0",
                "sha256": POLICY_SHA,
            }]
        step = {
            "step_id": step_id,
            "operation_id": operation,
            "depends_on": dependencies,
            "capability_ref": {
                "capability_id": f"test.structure.{operation}",
                "capability_version": "1.0.0",
                "operation_id": operation,
                "operation_version": "1.0.0",
                "provider_id": f"test-provider.{operation}",
            },
            "input_bindings": input_bindings,
            "output_bindings": [output_binding],
            "parameters": params,
            "parameter_sources": parameter_sources,
            "execution_policy": {"max_attempts": 1, "retryable_error_codes": []},
        }
        steps.append(step)
        descriptors.append(_descriptor(step, input_bindings, output_binding, calculator=calculator))

    recipe = {
        "schema_version": "1.1.0",
        "recipe_id": "synthetic-fragment-first-recipe",
        "model_type": "COORDINATION_COMPLEX",
        "status": "READY_FOR_REVIEW",
        "target_definition": {"geometry_type": "DISCRETE_MOLECULAR"},
        "composition": {"Cu": 1, "C": 1, "N": 1},
        "topology": {"vertices": ["Cu1"], "edges": [{"metal": "Cu1", "donor": "N1"}]},
        "electronic_state": {"charge": 0, "multiplicity": 1, "spin_label": "SYNTHETIC_TEST"},
        "source_evidence_refs": [{
            "evidence_id": "evidence-fixture",
            "source_sha256": EVIDENCE_SHA,
            "locator": {"kind": "fixture", "value": "synthetic://source-fragment"},
        }],
        "decision_records": [],
        "evidence_gaps": [],
        "construction_steps": steps,
    }
    external_inputs = {
        "evidence-fixture": {
            "verified": True,
            "evidence_id": "evidence-fixture",
            "sha256": EVIDENCE_SHA,
            "data_type": "source_structure_reference",
            "format_id": "json",
            "schema_version": "1.0.0",
        }
    }
    return recipe, descriptors, external_inputs


class TestVerifiedForScopeDescriptorGate(unittest.TestCase):
    def _descriptor(self):
        return {
            "integration_status": "VERIFIED_FOR_SCOPE",
            "execution_status": "AVAILABLE",
            "applicability_status": "VERIFIED_FOR_SCOPE",
            "license_status": "VERIFIED",
            "source_evidence_status": "RUNTIME_TYPED_EVIDENCE_REFS_REQUIRED",
            "platform_applicability_status": "VERIFIED",
            "platforms": ["linux"],
            "model_families": ["FINITE_CLUSTER"],
            "supported_elements": {"status": "VERIFIED", "elements": ["Cu"]},
            "geometry_applicability_status": "VERIFIED",
            "geometry_types": ["icosahedron"],
            "verified_scopes": [{
                "element": "Cu",
                "composition": {"Cu": 13},
                "geometry": "icosahedron",
                "constructor": "ase.cluster.Icosahedron",
            }],
            "dependencies": [{"name": "ASE", "version": "3.30.0", "status": "VERIFIED"}],
            "required_limit_fields": ["max_atoms"],
            "limits": {"max_atoms": 13},
            "input_contract": [],
            "output_contract": [{
                "output_name": "candidate_structure",
                "data_type": "structure_candidate",
                "format_id": "application/vnd.pipeline.structure-candidate+extxyz",
                "schema_version": "1.0.0",
                "validator_operation_id": "validate_selected_finite_cluster_candidate_readback",
                "validator_status": "VERIFIED",
            }],
        }

    def _step(self):
        return {
            "step_id": "build-selected-finite-cluster-candidate",
            "parameters": {"max_atoms": 13},
            "parameter_sources": [{"source_kind": "APPROVED_POLICY", "sha256": POLICY_SHA}],
            "input_bindings": [],
            "output_bindings": [{
                "output_name": "candidate_structure",
                "data_type": "structure_candidate",
                "format_id": "application/vnd.pipeline.structure-candidate+extxyz",
                "schema_version": "1.0.0",
                "validator_operation_id": "validate_selected_finite_cluster_candidate_readback",
            }],
        }

    def _recipe(self):
        return {
            "model_type": "FINITE_CLUSTER",
            "composition": {"Cu": 13},
            "target_definition": {
                "geometry_type": "icosahedron",
                "constructor": "ase.cluster.Icosahedron",
            },
            "source_evidence_refs": [{
                "evidence_id": "cu13-source",
                "source_sha256": EVIDENCE_SHA,
                "locator": {"kind": "fixture", "value": "fixture://cu13"},
            }],
        }

    def test_runtime_typed_evidence_and_exact_published_scope_are_accepted(self):
        blockers = orchestrator._descriptor_blockers(
            self._descriptor(), self._step(), self._recipe(), platform="linux",
        )
        self.assertEqual(blockers, [])

    def test_scope_claim_cannot_be_reused_for_au13_or_other_constructor(self):
        recipe = self._recipe()
        recipe["composition"] = {"Au": 13}
        recipe["target_definition"] = {
            "geometry_type": "cuboctahedron",
            "constructor": "ase.cluster.Octahedron",
        }
        descriptor = self._descriptor()
        descriptor["supported_elements"]["elements"] = ["Cu", "Au"]
        descriptor["geometry_types"] = ["icosahedron", "cuboctahedron"]
        blockers = orchestrator._descriptor_blockers(
            descriptor, self._step(), recipe, platform="linux",
        )
        self.assertTrue(any("exact requested scope" in item for item in blockers), blockers)

    def test_runtime_typed_evidence_status_requires_real_recipe_evidence_refs(self):
        recipe = self._recipe()
        recipe["source_evidence_refs"] = []
        blockers = orchestrator._descriptor_blockers(
            self._descriptor(), self._step(), recipe, platform="linux",
        )
        self.assertTrue(any("runtime EvidenceRefs" in item for item in blockers), blockers)

    def test_approved_by_user_decisionrecord_is_a_resolved_lifecycle_state(self):
        recipe, _, _ = _make_fixture()
        recipe["decision_records"] = [{
            "decision_id": "decision-cu13-approved",
            "subject": "finite_cluster_candidate_selection",
            "status": "APPROVED_BY_USER",
        }]
        orchestrator._readiness_gate(recipe)


class TestConstructionStepOrchestrator(unittest.TestCase):
    def _runner(self, *, fail_operation=None, mutate_extract=False):
        calls = []

        def run(step, resolved_inputs, attempt_root):
            operation = step["operation_id"]
            calls.append(operation)
            if operation == fail_operation:
                return {"status": "FAILED", "error_code": "TOPOLOGY_UNSUPPORTED", "message": "fixture failure"}
            output_binding = step["output_bindings"][0]
            filename = output_binding["output_name"] + ".json"
            path = attempt_root / filename
            provenance = _provenance()
            candidate_id = "candidate-001"
            independent_reports = []
            if operation == "optimize_local_geometry":
                provenance["candidate_id"] = candidate_id
                payload = {"schema_version": "1.0.0", "operation": operation, "candidate_id": candidate_id}
                path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
            elif operation in {"validate_candidate_geometry", "validate_candidate_topology"}:
                candidate_input = resolved_inputs["input_from_optimize"]
                structure_sha = candidate_input["sha256"]
                candidate_id = candidate_input.get("candidate_id") or candidate_input["provenance"]["candidate_id"]
                report = {
                    "schema_version": "StructureValidationReport/1.0.0",
                    "validator_id": operation,
                    "operation_id": operation,
                    "validator_version": "1.0.0",
                    "status": "PASS",
                    "report_id": f"report-{operation}",
                    "candidate_id": candidate_id,
                    "builder_request_id": "builder-request-001",
                    "input_ids": {"source_artifact_ids": ["artifact-source-001"]},
                    "input_sha256s": {"candidate": structure_sha},
                    "output_sha256s": {"builder_structure": structure_sha},
                    "checks": [{"check_id": f"{operation}-check", "status": "PASS"}],
                    "violations": [],
                }
                report["output_report_sha256"] = orchestrator.canonical_sha256(report)
                report_bytes = json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
                report_path = attempt_root / f"{operation}.report.json"
                report_path.write_bytes(report_bytes)
                report["report_path"] = str(report_path.resolve())
                report["report_file_sha256"] = hashlib.sha256(report_bytes).hexdigest()
                independent_reports = [report]
                wrapper = {"schema_version": output_binding["schema_version"], "reports": [report]}
                path.write_text(json.dumps(wrapper, ensure_ascii=False, sort_keys=True), encoding="utf-8")
                provenance.update({
                    "candidate_id": candidate_id,
                    "builder_request_id": report["builder_request_id"],
                    "source_artifact_ids": report["input_ids"]["source_artifact_ids"],
                    "output_sha256s": report["output_sha256s"],
                    "validation_report_sha256": report["output_report_sha256"],
                })
            else:
                path.write_text(json.dumps({"schema_version": "1.0.0", "operation": operation}), encoding="utf-8")
            output_record = {
                "path": filename,
                "data_type": output_binding["data_type"],
                "format_id": output_binding["format_id"],
                "schema_version": output_binding["schema_version"],
                "provenance": provenance,
                "metrics": {"converged": True},
            }
            if independent_reports:
                output_record["independent_validation_reports"] = independent_reports
                output_record["candidate_id"] = candidate_id
            return {
                "status": "SUCCEEDED",
                "outputs": {output_binding["output_name"]: output_record},
            }

        def validate(binding, output, attempt_root):
            return {
                "operation_id": binding["validator_operation_id"],
                "status": "PASS",
                "output_sha256": output["sha256"],
            }

        return run, validate, calls

    def test_source_to_unapproved_review_candidate_fanout_fanin(self):
        recipe, descriptors, external = _make_fixture()
        runner, validator, calls = self._runner()
        with tempfile.TemporaryDirectory() as temp:
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=Path(temp) / "run",
                operation_descriptors=descriptors,
                operation_runner=runner, validator_runner=validator,
                external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(result["status"], "CANDIDATES_READY_FOR_REVIEW", result["diagnostics"])
            self.assertEqual(len(calls), 10)
            self.assertEqual(result["provenance"]["execution_order"], [
                "extract", "assemble", "audit", "multi", "search",
                "optimize", "geometry", "topology", "cluster", "package",
            ])
            self.assertEqual(len(result["candidate_structures"]), 1)
            self.assertEqual(result["candidate_structures"][0]["candidate_state"], "REVIEW_READY")
            candidate = result["candidate_structures"][0]
            reports = candidate["independent_validation_reports"]
            self.assertEqual({item["validator_id"] for item in reports}, {"validate_candidate_geometry", "validate_candidate_topology"})
            self.assertTrue(all(item["status"] == "PASS" for item in reports))
            self.assertTrue(all(item["candidate_id"] == candidate["candidate_id"] for item in reports))
            self.assertTrue(all(item["output_sha256s"]["builder_structure"] == candidate["sha256"] for item in reports))
            self.assertTrue(all(item["report_file_sha256"] and item["output_report_sha256"] and item["report_id"] for item in reports))
            self.assertEqual({tuple(item["input_ids"]["source_artifact_ids"]) for item in reports}, {("artifact-source-001",)})
            for report in reports:
                raw_report = json.loads(Path(report["report_path"]).read_text(encoding="utf-8"))
                self.assertEqual(raw_report["report_id"], report["report_id"])
                self.assertEqual(raw_report["output_report_sha256"], report["output_report_sha256"])
                report_body = dict(raw_report)
                expected_content_sha = report_body.pop("output_report_sha256")
                self.assertEqual(orchestrator.canonical_sha256(report_body), expected_content_sha)
                self.assertEqual(hashlib.sha256(Path(report["report_path"]).read_bytes()).hexdigest(), report["report_file_sha256"])
            self.assertFalse(result["provenance"]["scientific_approval"])
            self.assertEqual(result["provenance"]["candidate_approval_state"], "UNAPPROVED")
            self.assertEqual(len(result["step_receipts"]), 10)
            self.assertTrue(all(item["receipt_sha256"] for item in result["step_receipts"]))

    def test_missing_source_evidence_blocks_before_output_directory_or_provider(self):
        recipe, descriptors, external = _make_fixture()
        recipe["source_evidence_refs"] = []
        runner, validator, calls = self._runner()
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "must-not-exist"
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=output, operation_descriptors=descriptors,
                operation_runner=runner, validator_runner=validator,
                external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(result["diagnostics"][0]["code"], "SOURCE_NOT_FOUND")
            self.assertFalse(output.exists())
            self.assertEqual(calls, [])

    def test_formula_only_coordination_recipe_requires_scientific_decision(self):
        recipe, descriptors, external = _make_fixture()
        recipe["topology"] = None
        runner, validator, calls = self._runner()
        with tempfile.TemporaryDirectory() as temp:
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=Path(temp) / "blocked", operation_descriptors=descriptors,
                operation_runner=runner, validator_runner=validator,
                external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(result["status"], "DECISION_REQUIRED")
            self.assertEqual(result["diagnostics"][0]["code"], "DECISION_REQUIRED")
            self.assertEqual(calls, [])

    def test_unresolved_decision_record_blocks_execution(self):
        recipe, descriptors, external = _make_fixture()
        recipe["decision_records"] = [{"decision_id": "choose-donor", "status": "PENDING"}]
        runner, validator, calls = self._runner()
        with tempfile.TemporaryDirectory() as temp:
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=Path(temp) / "blocked", operation_descriptors=descriptors,
                operation_runner=runner, validator_runner=validator,
                external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(result["status"], "DECISION_REQUIRED")
            self.assertEqual(calls, [])

    def test_plannable_only_provider_never_invoked(self):
        recipe, descriptors, external = _make_fixture()
        descriptors[0]["integration_status"] = "PLANNABLE_ONLY"
        runner, validator, calls = self._runner()
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "blocked"
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=output, operation_descriptors=descriptors,
                operation_runner=runner, validator_runner=validator,
                external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(result["status"], "TOOL_UNAVAILABLE")
            self.assertEqual(result["diagnostics"][0]["code"], "OPERATION_NOT_VERIFIED")
            self.assertFalse(output.exists())
            self.assertEqual(calls, [])

    def test_missing_donor_ids_fail_fragment_graph_audit(self):
        recipe, descriptors, external = _make_fixture()
        runner, validator, calls = self._runner()
        original = runner

        def without_donors(step, inputs, attempt_root):
            result = original(step, inputs, attempt_root)
            if step["step_id"] == "extract":
                result["outputs"]["fragments"]["provenance"]["donor_atom_ids"] = []
            return result

        with tempfile.TemporaryDirectory() as temp:
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=Path(temp) / "bad-donors",
                operation_descriptors=descriptors, operation_runner=without_donors,
                validator_runner=validator, external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(result["diagnostics"][0]["code"], "FRAGMENT_GRAPH_UNRESOLVED")
            self.assertNotIn("assemble_fragment_topology", calls)

    def test_fragment_mapping_loss_fails_closed(self):
        recipe, descriptors, external = _make_fixture()
        runner, validator, calls = self._runner()

        def mapping_loss(step, inputs, attempt_root):
            result = runner(step, inputs, attempt_root)
            if step["step_id"] == "extract":
                result["outputs"]["fragments"]["provenance"]["source_to_fragment_atom_id_map"].pop("src:C1")
            return result

        with tempfile.TemporaryDirectory() as temp:
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=Path(temp) / "mapping-loss",
                operation_descriptors=descriptors, operation_runner=mapping_loss,
                validator_runner=validator, external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(result["diagnostics"][0]["code"], "FRAGMENT_GRAPH_UNRESOLVED")
            self.assertNotIn("assemble_fragment_topology", calls)

    def test_topology_validator_failure_blocks_clustering_and_packaging(self):
        recipe, descriptors, external = _make_fixture()
        runner, validator, calls = self._runner()

        def bad_validator(binding, output, attempt_root):
            if binding["validator_operation_id"] == "validate_validate_candidate_topology":
                return {"operation_id": binding["validator_operation_id"], "status": "FAIL"}
            return validator(binding, output, attempt_root)

        with tempfile.TemporaryDirectory() as temp:
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=Path(temp) / "bad-topology",
                operation_descriptors=descriptors, operation_runner=runner,
                validator_runner=bad_validator, external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(result["diagnostics"][0]["code"], "CANDIDATE_VALIDATION_FAILED")
            self.assertNotIn("cluster_topology_consistent_candidates", calls)
            self.assertNotIn("package_review_candidates", calls)

    def test_unsupported_calculator_is_rejected_before_any_provider_call(self):
        recipe, descriptors, external = _make_fixture()
        search_step = next(item for item in recipe["construction_steps"] if item["step_id"] == "search")
        search_step["parameters"]["calculator_assessment"]["status"] = "UNVERIFIED"
        runner, validator, calls = self._runner()
        with tempfile.TemporaryDirectory() as temp:
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=Path(temp) / "bad-calculator",
                operation_descriptors=descriptors, operation_runner=runner,
                validator_runner=validator, external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(result["diagnostics"][0]["code"], "CALCULATOR_OUT_OF_DOMAIN")
            self.assertEqual(calls, [])

    def test_calculator_element_and_charge_spin_scope_must_match_recipe(self):
        recipe, descriptors, external = _make_fixture()
        search_step = next(item for item in recipe["construction_steps"] if item["step_id"] == "search")
        search_step["parameters"]["calculator_assessment"]["supported_elements"] = ["Cu", "C"]
        runner, validator, calls = self._runner()
        with tempfile.TemporaryDirectory() as temp:
            element_result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=Path(temp) / "element-scope",
                operation_descriptors=descriptors, operation_runner=runner,
                validator_runner=validator, external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(element_result["diagnostics"][0]["code"], "CALCULATOR_OUT_OF_DOMAIN")
            self.assertEqual(calls, [])

        recipe, descriptors, external = _make_fixture()
        search_step = next(item for item in recipe["construction_steps"] if item["step_id"] == "search")
        search_step["parameters"]["calculator_assessment"]["supported_multiplicities"] = [3]
        with tempfile.TemporaryDirectory() as temp:
            spin_result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=Path(temp) / "spin-scope",
                operation_descriptors=descriptors, operation_runner=runner,
                validator_runner=validator, external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(spin_result["diagnostics"][0]["code"], "CALCULATOR_OUT_OF_DOMAIN")
            self.assertEqual(calls, [])

    def test_step_search_budget_cannot_exceed_verified_provider_limit(self):
        recipe, descriptors, external = _make_fixture()
        multi_step = next(item for item in recipe["construction_steps"] if item["step_id"] == "multi")
        multi_step["parameters"]["max_candidates"] = 4
        runner, validator, calls = self._runner()
        with tempfile.TemporaryDirectory() as temp:
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=Path(temp) / "oversized-budget",
                operation_descriptors=descriptors, operation_runner=runner,
                validator_runner=validator, external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(result["diagnostics"][0]["code"], "OPERATION_NOT_VERIFIED")
            self.assertIn("within the provider's verified budget", result["diagnostics"][0]["message"])
            self.assertEqual(calls, [])

    def test_calculator_without_forces_is_rejected_before_provider_call(self):
        recipe, descriptors, external = _make_fixture()
        search_step = next(item for item in recipe["construction_steps"] if item["step_id"] == "search")
        search_step["parameters"]["calculator_assessment"]["force_support"] = False
        runner, validator, calls = self._runner()
        with tempfile.TemporaryDirectory() as temp:
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=Path(temp) / "no-forces",
                operation_descriptors=descriptors, operation_runner=runner,
                validator_runner=validator, external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(result["diagnostics"][0]["code"], "CALCULATOR_OUT_OF_DOMAIN")
            self.assertEqual(calls, [])

    def test_failed_search_convergence_blocks_downstream(self):
        recipe, descriptors, external = _make_fixture()
        runner, validator, calls = self._runner()

        def unconverged(step, inputs, attempt_root):
            result = runner(step, inputs, attempt_root)
            if step["step_id"] == "search":
                result["outputs"]["exploration_candidates"]["metrics"]["converged"] = False
            return result

        with tempfile.TemporaryDirectory() as temp:
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=Path(temp) / "unconverged",
                operation_descriptors=descriptors, operation_runner=unconverged,
                validator_runner=validator, external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(result["diagnostics"][0]["code"], "CANDIDATE_VALIDATION_FAILED")
            self.assertNotIn("optimize_local_geometry", calls)

    def test_dangling_dependency_and_cycle_are_rejected(self):
        recipe, descriptors, external = _make_fixture()
        runner, validator, calls = self._runner()
        recipe["construction_steps"][1]["depends_on"] = ["missing-step"]
        with tempfile.TemporaryDirectory() as temp:
            dangling = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=Path(temp) / "dangling",
                operation_descriptors=descriptors, operation_runner=runner,
                validator_runner=validator, external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(dangling["diagnostics"][0]["code"], "DANGLING_STEP_DEPENDENCY")
            self.assertEqual(calls, [])

        recipe, descriptors, external = _make_fixture()
        recipe["construction_steps"][0]["depends_on"] = ["package"]
        with tempfile.TemporaryDirectory() as temp:
            cyclic = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=Path(temp) / "cyclic",
                operation_descriptors=descriptors, operation_runner=runner,
                validator_runner=validator, external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(cyclic["diagnostics"][0]["code"], "CONSTRUCTION_STEP_CYCLE")
            self.assertEqual(calls, [])

    def test_topology_unsupported_maps_to_tool_unavailable(self):
        recipe, descriptors, external = _make_fixture()
        runner, validator, calls = self._runner(fail_operation="run_constrained_global_exploration")
        with tempfile.TemporaryDirectory() as temp:
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=Path(temp) / "unsupported-topology",
                operation_descriptors=descriptors, operation_runner=runner,
                validator_runner=validator, external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(result["status"], "TOOL_UNAVAILABLE")
            self.assertEqual(result["diagnostics"][0]["code"], "TOPOLOGY_UNSUPPORTED")
            self.assertNotIn("optimize_local_geometry", calls)

    def test_failed_step_requires_declared_explicit_retry(self):
        recipe, descriptors, external = _make_fixture()
        extract = next(item for item in recipe["construction_steps"] if item["step_id"] == "extract")
        extract["execution_policy"] = {
            "max_attempts": 2,
            "retryable_error_codes": ["SOURCE_TRUNCATED"],
        }
        calls = []
        first_attempt = {"failed": False}

        def fail_once(step, inputs, attempt_root):
            calls.append((step["step_id"], step["operation_id"]))
            if step["step_id"] == "extract" and not first_attempt["failed"]:
                first_attempt["failed"] = True
                return {"status": "FAILED", "error_code": "SOURCE_TRUNCATED", "message": "fixture interrupted source"}
            binding = step["output_bindings"][0]
            path = attempt_root / (binding["output_name"] + ".json")
            path.write_text(json.dumps({"schema_version": "1.0.0"}), encoding="utf-8")
            return {"status": "SUCCEEDED", "outputs": {
                binding["output_name"]: {
                    "path": path.name, "data_type": binding["data_type"],
                    "format_id": binding["format_id"], "schema_version": binding["schema_version"],
                    "provenance": _provenance(), "metrics": {"converged": True},
                }
            }}

        def validate(binding, output, attempt_root):
            return {"operation_id": binding["validator_operation_id"], "status": "PASS"}

        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "retry-run"
            first = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=output, operation_descriptors=descriptors,
                operation_runner=fail_once, validator_runner=validate,
                external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(first["diagnostics"][0]["code"], "SOURCE_TRUNCATED")
            self.assertEqual(calls, [("extract", "extract_source_fragments")])

            blocked_reentry = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=output, operation_descriptors=descriptors,
                operation_runner=fail_once, validator_runner=validate,
                external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(blocked_reentry["diagnostics"][0]["code"], "SOURCE_TRUNCATED")
            self.assertEqual(len(calls), 1)

            retried = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=output, operation_descriptors=descriptors,
                operation_runner=fail_once, validator_runner=validate,
                external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
                retry_failed_steps=["extract"],
            )
            self.assertEqual(retried["status"], "CANDIDATES_READY_FOR_REVIEW", retried["diagnostics"])
            self.assertEqual(calls[0], ("extract", "extract_source_fragments"))
            self.assertEqual(calls[1], ("extract", "extract_source_fragments"))
            extract_receipts = [
                item for item in retried["step_receipts"] if item["step_id"] == "extract"
            ]
            self.assertEqual(extract_receipts[0]["attempt"], 2)

    def test_stale_step_output_sha_is_detected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "output.json"
            output.write_text('{"ok": true}', encoding="utf-8")
            reference = {
                "path": str(output),
                "sha256": orchestrator.sha256_file(output),
                "output_id": "step-output-test",
            }
            output.write_text('{"ok": false}', encoding="utf-8")
            with self.assertRaises(orchestrator.ConstructionStepError) as caught:
                orchestrator._validate_step_output_ref("producer.output", {"producer.output": reference})
            self.assertEqual(caught.exception.code, "STALE_STEP_OUTPUT_SHA")

    def test_successful_reentry_reuses_receipts_and_does_not_reinvoke_provider(self):
        recipe, descriptors, external = _make_fixture()
        runner, validator, calls = self._runner()
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "run"
            first = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=output, operation_descriptors=descriptors,
                operation_runner=runner, validator_runner=validator,
                external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(first["status"], "CANDIDATES_READY_FOR_REVIEW")
            first_calls = list(calls)
            second = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=output, operation_descriptors=descriptors,
                operation_runner=runner, validator_runner=validator,
                external_inputs=external, platform="linux", calculator_bindings=_calculator_bindings(),
            )
            self.assertEqual(second["status"], "CANDIDATES_READY_FOR_REVIEW", second["diagnostics"])
            self.assertEqual(calls, first_calls)
            self.assertEqual(len(second["step_receipts"]), 10)
            artifact_dir = os.environ.get("MODELRECIPE_ORCHESTRATION_ARTIFACT_DIR")
            if artifact_dir:
                shutil.copytree(output, Path(artifact_dir), dirs_exist_ok=True)
                report = {
                    "classification": "SYNTHETIC_TEST_ONLY",
                    "status": first["status"],
                    "recipe_id": recipe["recipe_id"],
                    "execution_order": first["provenance"]["execution_order"],
                    "candidate_count": len(first["candidate_structures"]),
                    "step_receipt_count": len(first["step_receipts"]),
                    "scientific_approval": False,
                    "artifact_registration": "NOT_PERFORMED",
                }
                Path(artifact_dir, "acceptance_report.json").write_text(
                    json.dumps(report, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )


class TestIssue170AdditionalContracts(unittest.TestCase):
    def test_missing_actual_calculator_blocks_before_output_or_provider_side_effects(self):
        recipe, descriptors, external = _make_fixture()
        runner, validator, calls = TestConstructionStepOrchestrator()._runner()
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "missing-calculator"
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=output, operation_descriptors=descriptors,
                operation_runner=runner, validator_runner=validator,
                external_inputs=external, platform="linux",
            )
            self.assertEqual(result["diagnostics"][0]["code"], "CALCULATOR_UNAVAILABLE")
            self.assertEqual(calls, [])
            self.assertFalse(output.exists())

    def test_calculator_scope_fingerprint_mismatch_blocks_before_output(self):
        recipe, descriptors, external = _make_fixture()
        runner, validator, calls = TestConstructionStepOrchestrator()._runner()
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "wrong-calculator-scope"
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=output, operation_descriptors=descriptors,
                operation_runner=runner, validator_runner=validator, external_inputs=external,
                calculator_bindings=_calculator_bindings(scope_sha="e" * 64), platform="linux",
            )
            self.assertEqual(result["diagnostics"][0]["code"], "CALCULATOR_OUT_OF_DOMAIN")
            self.assertEqual(calls, [])
            self.assertFalse(output.exists())

    def test_energy_only_calculator_object_is_rejected_even_with_force_claim(self):
        recipe, descriptors, external = _make_fixture()
        runner, validator, calls = TestConstructionStepOrchestrator()._runner()
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "energy-only-calculator"
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=output, operation_descriptors=descriptors,
                operation_runner=runner, validator_runner=validator, external_inputs=external,
                calculator_bindings=_calculator_bindings(calculator=_EnergyOnlyCalculator()), platform="linux",
            )
            self.assertEqual(result["diagnostics"][0]["code"], "CALCULATOR_OUT_OF_DOMAIN")
            self.assertEqual(calls, [])
            self.assertFalse(output.exists())

    def test_data_analysis_artifact_from_another_project_run_is_blocked(self):
        recipe, descriptors, external = _make_fixture()
        recipe["project_run_id"] = "project-run-current"
        step = next(item for item in recipe["construction_steps"] if item["step_id"] == "extract")
        binding = next(item for item in step["input_bindings"] if item["source_kind"] == "MANIFEST_EVIDENCE")
        binding["source_kind"] = "DATA_ANALYSIS_ARTIFACT"
        binding["source_ref"] = "foreign-artifact"
        external["foreign-artifact"] = {
            "verified": True, "artifact_id": "artifact-from-another-run",
            "project_run_id": "project-run-previous", "sha256": EVIDENCE_SHA,
            "data_type": binding["data_type"], "format_id": binding["expected_format_id"],
            "schema_version": binding["expected_schema_version"],
        }
        runner, validator, calls = TestConstructionStepOrchestrator()._runner()
        with tempfile.TemporaryDirectory() as temp:
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=Path(temp) / "cross-run", operation_descriptors=descriptors,
                operation_runner=runner, validator_runner=validator, external_inputs=external,
                calculator_bindings=_calculator_bindings(), platform="linux",
            )
            self.assertEqual(result["diagnostics"][0]["code"], "CROSS_RUN_ARTIFACT_BLOCKED")
            self.assertEqual(calls, [])

    def test_corrupt_step_output_is_rejected_before_downstream_provider(self):
        recipe, descriptors, external = _make_fixture()
        calls = []
        def run(step, resolved_inputs, attempt_root):
            calls.append(step["step_id"])
            binding = step["output_bindings"][0]
            path = attempt_root / (binding["output_name"] + ".json")
            path.write_text(json.dumps({"operation": step["operation_id"]}), encoding="utf-8")
            return {"status": "SUCCEEDED", "outputs": {binding["output_name"]: {
                "path": path.name, "data_type": binding["data_type"],
                "format_id": binding["format_id"], "schema_version": binding["schema_version"],
                "provenance": _provenance(), "metrics": {"converged": True},
            }}}
        def corrupt_after_hash(binding, output, attempt_root):
            if output.get("output_name") == "fragments":
                Path(output["path"]).write_text('{"corrupted":true}', encoding="utf-8")
            return {"operation_id": binding["validator_operation_id"], "status": "PASS"}
        with tempfile.TemporaryDirectory() as temp:
            result = orchestrator.orchestrate_model_recipe_dag(
                recipe, output_dir=Path(temp) / "corrupt-handoff", operation_descriptors=descriptors,
                operation_runner=run, validator_runner=corrupt_after_hash, external_inputs=external,
                calculator_bindings=_calculator_bindings(), platform="linux",
            )
            self.assertEqual(result["diagnostics"][0]["code"], "STALE_STEP_OUTPUT_SHA")
            self.assertEqual(calls, ["extract"])

    def test_public_dag_entrypoint_uses_same_dag_api_with_test_only_runner_seams(self):
        recipe, descriptors, external = _make_fixture()
        runner, validator, calls = TestConstructionStepOrchestrator()._runner()
        with tempfile.TemporaryDirectory() as temp:
            result = model_recipe_dag_dispatch.execute_model_recipe_v11_dag(
                recipe, output_dir=Path(temp) / "public-dag-api", external_inputs=external,
                calculator_bindings=_calculator_bindings(),
                _test_seams={"operation_descriptors": descriptors, "operation_runner": runner,
                             "validator_runner": validator},
            )
            self.assertEqual(result["status"], "CANDIDATES_READY_FOR_REVIEW", result["diagnostics"])
            self.assertEqual(len(calls), 10)
            self.assertEqual(len(result["step_receipts"]), 10)

    @unittest.skipUnless(importlib.util.find_spec("numpy") is not None, "NumPy is not installed in this lightweight workflow.")
    def test_current_public_provider_exports_match_issue84_issue86_contracts(self):
        from pipeline_contracts.model_plugins import structure
        from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY
        for name in ("build_explicit_coordination_complex", "assemble_source_backed_fragments",
                     "generate_rigid_body_placement_seeds", "run_constrained_minima_hopping"):
            self.assertTrue(callable(getattr(structure, name, None)), name)
        descriptors = MODEL_PLUGIN_REGISTRY.operation_descriptors("COORDINATION_COMPLEX")
        operation_ids = {item.get("operation_id") for item in descriptors}
        self.assertTrue({"assemble_fragment_topology", "generate_multi_start_configurations",
                         "run_constrained_global_exploration"}.issubset(operation_ids))

    def test_production_dispatch_fails_closed_when_public_validator_contract_is_unavailable(self):
        recipe, _, external = _make_fixture()
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "validator-contract-unavailable"
            unavailable = model_recipe_dag_dispatch.ConstructionStepError(
                "PUBLIC_VALIDATOR_CONTRACT_UNAVAILABLE",
                "Synthetic test: the public validator module is intentionally unavailable.",
                status="BLOCKED",
            )
            # The integrated branch includes #169. Simulate an incomplete future
            # checkout explicitly rather than depending on whether the base branch
            # happens to contain validator files.
            with patch.object(
                model_recipe_dag_dispatch,
                "_public_validator_module",
                side_effect=unavailable,
            ):
                result = model_recipe_dag_dispatch.execute_model_recipe_v11_dag(
                    recipe, output_dir=output, external_inputs=external,
                    calculator_bindings=_calculator_bindings(),
                )
            self.assertEqual(result["diagnostics"][0]["code"], "PUBLIC_VALIDATOR_CONTRACT_UNAVAILABLE")
            self.assertEqual(result["status"], "IMPLEMENTATION_GAP")
            self.assertFalse(output.exists())

    def test_public_dispatch_preserves_primary_validator_report_and_lineage_reads_original_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            report = {
                "schema_version": "StructureValidationReport/1.0.0",
                "validator_id": "validate_candidate_geometry",
                "operation_id": "validate_candidate_geometry",
                "validator_version": "1.0.0",
                "status": "PASS",
                "report_id": "validation-report-geometry-fixture",
                "candidate_id": "candidate-fixture",
                "builder_request_id": "builder-request-fixture",
                "input_ids": {"source_artifact_ids": ["artifact-source-fixture"]},
                "input_sha256s": {"candidate": "a" * 64},
                "output_sha256s": {"builder_structure": "b" * 64},
                "policy_sha256": "c" * 64,
                "checks": [{"check_id": "minimum-separations", "status": "PASS"}],
                "violations": [],
                "provenance": {"candidate_id": "candidate-fixture"},
            }
            report["output_report_sha256"] = orchestrator.canonical_sha256(report)
            report_bytes = orchestrator.canonical_json(report).encode("utf-8")
            report_path = root / "validate_candidate_geometry.json"
            report_path.write_bytes(report_bytes)
            report["report_path"] = str(report_path.resolve())
            report["report_file_sha256"] = hashlib.sha256(report_bytes).hexdigest()
            step = {
                "step_id": "geometry",
                "operation_id": "validate_candidate_geometry",
                "output_bindings": [{
                    "output_name": "geometry_reports",
                    "data_type": "validation_report_collection",
                    "format_id": "application/vnd.pipeline.validation-report-collection+json",
                    "schema_version": "1.0.0",
                }],
            }
            mapped = model_recipe_dag_dispatch._candidate_validator_step_output(step, report, root)
            output = mapped["outputs"]["geometry_reports"]
            self.assertEqual(output["independent_validation_reports"][0], report)
            self.assertEqual(output["provenance"]["candidate_id"], "candidate-fixture")
            self.assertEqual(output["provenance"]["source_artifact_ids"], ["artifact-source-fixture"])
            self.assertEqual(json.loads((root / output["path"]).read_text(encoding="utf-8"))["reports"][0], report)
            self.assertEqual(report_path.read_bytes(), report_bytes)
            seen = {}
            class _LineageValidators:
                @staticmethod
                def validate_geometry_report_lineage(request, *, output_dir=None):
                    seen.update(request)
                    return {"operation_id": "validate_geometry_report_lineage", "status": "PASS"}
            validator = model_recipe_dag_dispatch._public_validator_runner(_LineageValidators)
            validation = validator(
                {"validator_operation_id": "validate_geometry_report_lineage"},
                {**output, "path": str((root / output["path"]).resolve()), "independent_validation_reports": [report]},
                root,
            )
            self.assertEqual(validation["operation_id"], "validate_geometry_report_lineage")
            self.assertEqual(seen["report_path"], str(report_path.resolve()))
            self.assertEqual(seen["expected_report_file_sha256"], report["report_file_sha256"])
            self.assertEqual(seen["output_record"]["sha256"], report["report_file_sha256"])
            self.assertEqual(seen["output_record"]["provenance"]["output_sha256s"]["builder_structure"], "b" * 64)
            self.assertNotIn("project_run_id", report)


if __name__ == "__main__":
    unittest.main()
