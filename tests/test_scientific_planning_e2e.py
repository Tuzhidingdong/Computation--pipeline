from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from zipfile import ZipFile

from pipeline_contracts.cli import main as cli_main
from pipeline_contracts.project_pipeline import ProjectPipeline
from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.contracts import validate_bundle
from pipeline_contracts.scientific_planning.intent_compiler import compile_model_recipe
from pipeline_contracts.scientific_planning.plugin_registry import engine_planning, MODEL_PLUGIN_REGISTRY, run_structure_plugin
from pipeline_contracts.calculation_plan import PlanValidationError


_CURRENT_API = None


class PlanningFakeDataAnalysis:
    """Test double implementing the existing Data_analysis Artifact/Evidence API."""
    def __init__(self):
        self.files = {}
        self.registered = []
        self.analysis_runs = {}
        self.evidence_packages = {}

    def resolve_artifact_path(self, project_root, artifact_id):
        return str(self.files[artifact_id])

    def register_derived_artifact(self, project_root, file_path, *, source_artifact_ids,
                                  format_id, provenance, **metadata):
        path = Path(file_path).resolve(strict=True)
        digest = _sha(path)
        artifact_id = f"planning-artifact-{len(self.registered) + 1}"
        root = Path(project_root).resolve()
        record_path = root / "mock_data_analysis_registry" / f"{artifact_id}.json"
        record_path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "artifact_id": artifact_id, "sha256": digest, "format_id": format_id,
            "source_artifact_ids": list(source_artifact_ids),
            "source_locator": {"stored_path": path.as_uri()},
            "artifact": {"artifact_id": artifact_id, "sha256": digest, "format_id": format_id},
            "provenance": dict(provenance), "metadata": dict(metadata),
            "mock": True, "source_system": "SyntheticFixture",
        }
        record_path.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
        self.files[artifact_id] = path
        self.registered.append(record)
        return {**record, "record_path": str(record_path)}

    def create_dft_analysis_run_from_project(self, *, project_root, input_artifact_ids,
            output_artifacts, operation_id, operation_version, parameters, software,
            persist, status, structure_artifact_id, structure_sha256, approved_model_sha256,
            upstream_job_reference, parser_id, parser_version, units, assumptions, warnings,
            qc_status, environment):
        run_id = f"planning-analysis-{len(self.analysis_runs) + 1}"
        record = {
            "analysis_run_id": run_id, "input_artifact_ids": list(input_artifact_ids),
            "output_artifact_ids": [item["artifact_id"] for item in output_artifacts],
            "output_hashes": {
                item["artifact_id"]: item["sha256"] for item in output_artifacts
            },
            "operation_id": operation_id, "operation_version": operation_version,
            "parameters": dict(parameters), "software": dict(software), "persist": bool(persist),
            "status": status, "structure_artifact_id": structure_artifact_id,
            "structure_sha256": structure_sha256, "approved_model_sha256": approved_model_sha256,
            "upstream_job_reference": upstream_job_reference, "parser_id": parser_id,
            "parser_version": parser_version, "units": dict(units), "assumptions": list(assumptions),
            "warnings": list(warnings), "qc_status": qc_status, "environment": dict(environment),
        }
        self.analysis_runs[run_id] = record
        root = Path(project_root).resolve()
        record_path = root / "mock_data_analysis_registry" / f"{run_id}.json"
        record_path.parent.mkdir(parents=True, exist_ok=True)
        record_path.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
        return {"analysis_run": record, "record_path": str(record_path)}

    def build_evidence_package(self, *, dft_analysis_runs, question):
        evidence_id = f"planning-evidence-{len(self.evidence_packages) + 1}"
        record = {"evidence_package_id": evidence_id,
                  "dft_analysis_runs": list(dft_analysis_runs), "question": question}
        self.evidence_packages[evidence_id] = record
        return record


def build_test_integration(*, project_root, run_root):
    return {"data_analysis_api": _CURRENT_API}


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _write_docx(path: Path, *, include_topology: bool = False):
    text = (
        "research_question: Does the explicit Mock planning chain preserve source and Artifact identity? "
        "task: Verify the synthetic Cu-O structure's planning and provenance chain. "
        + (
            "For this test fixture, atom Cu1 and atom O1 are connected by one Cu-O coordination bond."
            if include_topology else
            "This is a synthetic planning integration fixture."
        )
        + " The supplied system is a molecular Cu-O cluster."
    )
    import xml.sax.saxutils as saxutils
    paragraphs = [text]
    body = "".join(
        '<w:p><w:r><w:t>' + saxutils.escape(paragraph) + '</w:t></w:r></w:p>'
        for paragraph in paragraphs
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body>' + body + '<w:sectPr/></w:body></w:document>'
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", xml)
    return path


def _write_extxyz(path: Path, *, cell=20.0, pbc="F F F", atoms=None,
                 include_atom_ids: bool = False):
    atoms = atoms or [("Cu", (0.0, 0.0, 0.0)), ("O", (2.0, 0.0, 0.0))]
    properties = "species:S:1:pos:R:3"
    if include_atom_ids:
        properties += ":atom_id:S:1"
    lines = [
        str(len(atoms)),
        f'Lattice="{cell} 0 0 0 {cell} 0 0 0 {cell}" Properties={properties} pbc="{pbc}"',
    ]
    symbol_counts = {}
    for symbol, (x, y, z) in atoms:
        symbol_counts[symbol] = symbol_counts.get(symbol, 0) + 1
        suffix = f" {symbol}{symbol_counts[symbol]}" if include_atom_ids else ""
        lines.append(f"{symbol} {x} {y} {z}{suffix}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _run_cli(args, allowed=(0, 2)):
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = cli_main(args)
    if code not in allowed:
        raise AssertionError(f"CLI exited {code}: {output.getvalue()}")
    return json.loads(output.getvalue()), code


def _profile_fields():
    return {
        "xc_functional": "PBE",
        "dispersion": "NONE",
        "basis_set": "DZVP-MOLOPT-SR-GTH",
        "pseudopotential": "GTH-PBE",
        "basis_file_name": "BASIS_MOLOPT",
        "potential_file_name": "GTH_POTENTIALS",
        "kind_definitions": {
            "Cu": {"element": "Cu", "basis_set": "DZVP-MOLOPT-SR-GTH", "potential": "GTH-PBE"},
            "O": {"element": "O", "basis_set": "DZVP-MOLOPT-SR-GTH", "potential": "GTH-PBE"},
        },
        "cutoff_ry": 400,
        "rel_cutoff_ry": 60,
        "scf": {"method": "OT", "eps_scf": 1e-6, "max_scf": 120},
        "charge": 0,
        "multiplicity": 1,
        "spin": "SINGLET",
        "uks": False,
        "center_coordinates": True,
        "poisson_solver": "MT",
        "poisson_periodicity": "NONE",
        "solvation": {"implicit": "NONE", "explicit": "NONE"},
        "software_version": "2025.2",
        "kpoints": {"value": None, "rationale": "Molecular structure is explicitly non-periodic; k-points do not apply.",
                    "status": "NOT_APPLICABLE"},
        "smearing": {"value": None, "rationale": "Molecular structure is explicitly non-periodic; smearing does not apply.",
                     "status": "NOT_APPLICABLE"},
    }


def _make_profile(path: Path, structure_artifact_id: str, structure_sha: str, *, omit_multiplicity=False):
    fields = _profile_fields()
    if omit_multiplicity:
        fields.pop("multiplicity")
    profile = {
        "scientific_planning": {
            "title": "Synthetic Mock planning E2E",
            "intent": {
                "research_question": "Does the explicit Mock planning chain preserve source and Artifact identity?",
                "research_goal": {
                    "research_object": "A synthetic Cu-O molecular test structure",
                    "comparison": "GEO_OPT geometry followed by single-point ENERGY",
                    "target_conclusion": "Verify provenance and planning integration only",
                },
                "requested_observables": ["optimized_geometry", "single_point_energy"],
                "requested_task_families": ["ELECTRONIC_STRUCTURE"],
                "constraints": [],
            },
            "model": {
                "model_type": "MOLECULE",
                "system_type": "molecule",
                "electronic_state": {"charge": 0, "multiplicity": None if omit_multiplicity else 1,
                                     "spin_label": "SINGLET"},
                "structure_artifact": {
                    "artifact_id": structure_artifact_id,
                    "sha256": structure_sha,
                },
                "target_definition": {
                    "scientific_role": "synthetic integration fixture",
                    "model_origin": "SUPPLIED",
                },
                "topology": {
                    "representation": "explicit_bond_graph",
                    "atoms": [
                        {"atom_id": "Cu1", "element": "Cu"},
                        {"atom_id": "O1", "element": "O"},
                    ],
                    "bonds": [{"atom1": "Cu1", "atom2": "O1", "kind": "coordination"}],
                },
                "validation_contract": {"source": "synthetic test profile"},
            },
            "method": {
                "engine": "cp2k",
                "software_version": "2025.2",
                "runtime_version_verified": False,
                "approved": True,
                "approved_profile_fields": fields,
            },
            "task_type": "cp2k.geo_opt",
            "execution": {
                "backend": "mock",
                "resource_profile": {
                    "profile_id": "synthetic-mock-resource-profile-v1",
                    "verified": True,
                    "source_ref": "approved-resource-profile",
                    "engine": "cp2k",
                    "task_type": "cp2k.geo_opt",
                    "uncertainty": "TEST_ONLY_NOT_A_PERFORMANCE_PREDICTION",
                    "allocation": {
                        "nodes": 1, "cpu_cores": 1, "mpi_ranks": 1, "openmp_threads": 1,
                        "gpu_count": 0, "memory_gb": 2, "walltime_seconds": 300, "scratch_gb": 1,
                    },
                },
            },
            "runtime": {
                "calculations": [
                    {"id": "relax", "operation": "cp2k.geo_opt", "tool_version": "2025.2",
                     "output_files": {"cp2k_output": "geo_opt.out",
                                      "optimized_structure": "optimized.extxyz"}},
                    {"id": "energy", "operation": "cp2k.energy", "tool_version": "2025.2",
                     "depends_on": ["relax"],
                     "output_files": {"cp2k_output": "energy.out"}},
                ],
                "analysis": {"operation": "dft.artifact.read", "reader_id": "synthetic-mock-reader"},
                "retry_policy": {"infrastructure_retries": 0},
            },
        }
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(profile, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return path

def _setup_project(tmp_path: Path, *, omit_multiplicity=False,
                   include_topology_evidence=False):
    global _CURRENT_API
    api = PlanningFakeDataAnalysis()
    root = tmp_path
    structure_path = _write_extxyz(
        root / "data" / "input_structure.extxyz",
        include_atom_ids=include_topology_evidence,
    )
    artifact_id = "registered-structure-001"
    api.files[artifact_id] = structure_path.resolve()
    profile_path = root / "project_profile.json"
    _make_profile(profile_path, artifact_id, _sha(structure_path), omit_multiplicity=omit_multiplicity)

    state_db = root / "state.sqlite"
    output_root = root / "project_runs"
    source_docx = _write_docx(
        root / "planning-e2e.docx", include_topology=include_topology_evidence,
    )
    started, _ = _run_cli([
        "project", "start", str(source_docx), "--project-id", "synthetic-planning-e2e",
        "--compiler", "generic", "--state-db", str(state_db), "--output-root", str(output_root),
    ])
    run_id = started["project_run_id"]
    reviewed, _ = _run_cli([
        "project", "review", run_id, "--state-db", str(state_db), "--output-root", str(output_root),
    ])
    evidence_ids = [item["evidence_id"] for item in reviewed["evidence"]]
    if include_topology_evidence:
        pipeline = ProjectPipeline(state_db, output_root)
        try:
            manifest = pipeline.lifecycle.manifest(run_id)
            if not evidence_ids:
                raise AssertionError("topology fixture requires a source Evidence ID")
            manifest["claims"] = list(manifest.get("claims") or []) + [{
                "claim_id": "synthetic-copper-oxygen-coordination",
                "field": "topology",
                "value": {
                    "representation": "explicit_bond_graph",
                    "atoms": [
                        {"atom_id": "Cu1", "element": "Cu"},
                        {"atom_id": "O1", "element": "O"},
                    ],
                    "bonds": [{"atom1": "Cu1", "atom2": "O1", "kind": "coordination"}],
                },
                "status": "CONFIRMED",
                "evidence_ids": [evidence_ids[0]],
            }]
            pipeline.lifecycle.update_manifest(run_id, manifest)
            manifest_path = output_root / run_id / "manifest.json"
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                encoding="utf-8",
            )
        finally:
            pipeline.close()
    # The source document explicitly contains this synthetic research question
    # and task. Bind both records to the exact first paragraph EvidenceRef rather
    # than deriving them from a heading or attaching unrelated prose.
    pipeline = ProjectPipeline(state_db, output_root)
    try:
        if not evidence_ids:
            raise AssertionError("synthetic planning fixture requires a research-question EvidenceRef")
        manifest = pipeline.lifecycle.manifest(run_id)
        manifest = pipeline.lifecycle.manifest(run_id)
        model_evidence_ids = sorted({
            str(evidence_id)
            for record in manifest.get("models", [])
            if isinstance(record, dict)
            for evidence_id in (
                record.get("evidence_ids")
                if isinstance(record.get("evidence_ids"), list)
                else [record.get("evidence_id")]
            )
            if evidence_id
        })
        # Include every exact EvidenceRef used by structured model records in
        # this explicit confirmation batch; no record is upgraded when even
        # one of its source IDs is absent from the owner's selected batch.
        evidence_ids = list(dict.fromkeys([*evidence_ids, *model_evidence_ids]))
        manifest["claims"] = list(manifest.get("claims") or []) + [{
            "claim_id": "SYNTHETIC_TEST-model-type",
            "field": "model_type",
            "value": "MOLECULE",
            "status": "requires_confirmation",
            "evidence_ids": sorted(set(evidence_ids)),
            "source_text": "The supplied system is a molecular Cu-O cluster.",
        }]
        manifest["tasks"] = list(manifest.get("tasks") or []) + [{
            "task_id": "SYNTHETIC_TEST-planning-task",
            "name": "Verify the synthetic Cu-O structure's planning and provenance chain",
            "status": "UNCONFIRMED",
            "evidence_ids": [evidence_ids[0]],
        }]
        # The generic source note declares no explicit input/output records and
        # no Project Profile values. Empty placeholders must not become data.
        manifest["input_outputs"] = {}
        manifest["profile_overlay"] = {
            "source_kind": "profile",
            "profile_source": str(profile_path),
            "profile_version": _sha(profile_path),
            "values": {},
        }
        manifest["profile_field_provenance"] = {}
        manifest["profile_reconciliation"] = list(manifest.get("profile_reconciliation") or [])
        pipeline.lifecycle.update_manifest(run_id, manifest)
        manifest_path = output_root / run_id / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    finally:
        pipeline.close()
    _run_cli([
        "project", "confirm", run_id, "--state-db", str(state_db), "--output-root", str(output_root),
        *sum((["--evidence-id", item] for item in evidence_ids), []),
        "--confirmed-by", "synthetic-test-owner", "--rationale", "Confirm test-only source note",
        "--changes", json.dumps({"decision": "confirm synthetic fixture source only"}),
    ])
    # Source-claim confirmation and owner approval are separate decisions. The
    # synthetic fixture records an explicit owner action for this exact DOCX ID.
    pipeline = ProjectPipeline(state_db, output_root)
    try:
        review = pipeline.build_manifest_evidence_review(run_id)
        identity_items = [
            item for item in review.get("package", {}).get("review_items", [])
            if item.get("field_path") == "source_document.identity"
            and item.get("category") == "OWNER_CONFIRMATION_REQUIRED"
            and item.get("blocks_evidence_review") is True
        ]
        if identity_items:
            if len(identity_items) != 1:
                raise AssertionError("synthetic fixture expected exactly one source-document identity owner item")
            approved = pipeline.approve_evidence_review_owner(
                run_id,
                field_path="source_document.identity",
                selected_value=identity_items[0]["raw_value"],
                approved_by="SYNTHETIC_TEST project owner",
                rationale="SYNTHETIC_TEST: explicitly approve this exact Frozen DOCX identity.",
            )
            if approved.get("status") != "EVIDENCE_REVIEW_READY":
                raise AssertionError(
                    "synthetic fixture owner approval did not complete Evidence Review: "
                    + json.dumps(approved.get("gate") or approved.get("diagnostics") or {}, ensure_ascii=False)
                )
    finally:
        pipeline.close()
    if include_topology_evidence:
        from pipeline_contracts.scientific_planning.intent_compiler import evidence_refs as manifest_evidence_refs
        pipeline = ProjectPipeline(state_db, output_root)
        try:
            manifest = pipeline.lifecycle.manifest(run_id)
            refs = manifest_evidence_refs(manifest)
            topology_refs = [
                item for item in refs
                if item.get("evidence_id") == evidence_ids[0]
            ]
            if len(topology_refs) != 1:
                raise AssertionError("topology fixture must resolve one exact confirmed Frozen-DOCX EvidenceRef")
            profile_data = json.loads(profile_path.read_text(encoding="utf-8"))
            model = profile_data["scientific_planning"]["model"]
            model["topology"]["source_evidence_refs"] = topology_refs
            model["validation_contract"]["topology_evidence_status"] = "CONFIRMED"
            profile_path.write_text(
                json.dumps(profile_data, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                encoding="utf-8",
            )
        finally:
            pipeline.close()
    _CURRENT_API = api
    return api, state_db, output_root, run_id, profile_path, root / "data"


def _declare_scientific_decision_gap(
    pipeline: ProjectPipeline, project_run_id: str, issue: dict,
) -> dict:
    """Add one explicit synthetic science gap and refresh the exact Run review."""
    manifest = pipeline.lifecycle.manifest(project_run_id)
    diagnostics = list(manifest.get("diagnostics") or [])
    diagnostic = dict(issue)
    diagnostic.update({"severity": "BLOCKING", "blocks_execution": True})
    diagnostics.append(diagnostic)
    manifest["diagnostics"] = diagnostics
    pipeline.lifecycle.update_manifest(project_run_id, manifest)
    manifest_path = pipeline._run_root(project_run_id) / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    # The earlier source-document owner approval is correctly stale after
    # changing the Manifest bytes. Remove that old fixture approval, then record
    # a fresh explicit approval against the new exact Manifest/Frozen DOCX pair.
    stage = pipeline.lifecycle.stage(project_run_id, "EVIDENCE_REVIEW")
    stage_outputs = dict(stage.get("outputs") or {})
    stage_outputs["owner_approvals"] = []
    pipeline.lifecycle.transition(
        project_run_id, "EVIDENCE_REVIEW", "BLOCKED",
        inputs=stage.get("inputs") or {}, outputs=stage_outputs,
        error="SYNTHETIC_TEST Manifest changed; re-approve the exact source identity.",
    )
    result = pipeline.build_manifest_evidence_review(project_run_id)
    identity_items = [
        item for item in (result.get("package") or {}).get("review_items", [])
        if item.get("field_path") == "source_document.identity"
        and item.get("category") == "OWNER_CONFIRMATION_REQUIRED"
        and item.get("blocks_evidence_review") is True
    ]
    if len(identity_items) != 1:
        raise AssertionError("SYNTHETIC_TEST expected one current source identity approval item")
    result = pipeline.approve_evidence_review_owner(
        project_run_id,
        field_path="source_document.identity",
        selected_value=identity_items[0]["raw_value"],
        approved_by="SYNTHETIC_TEST project owner",
        rationale="SYNTHETIC_TEST: re-approve this exact Frozen DOCX identity after the Manifest update.",
    )
    blockers = result.get("gate", {}).get("blockers", [])
    if (
        result.get("status") != "EVIDENCE_REVIEW_BLOCKED"
        or len(blockers) != 1
        or blockers[0].get("category") != "SCIENTIFIC_DECISION_REQUIRED"
        or blockers[0].get("field_path") != issue["field_path"]
    ):
        raise AssertionError(
            "SYNTHETIC_TEST expected exactly the declared scientific decision blocker: "
            + json.dumps({
                "status": result.get("status"),
                "gate": result.get("gate"),
                "diagnostics": result.get("diagnostics"),
            }, ensure_ascii=False)
        )
    return result


class ScientificPlanningE2ETests(unittest.TestCase):
    def test_e2e_1_plan_approve_and_run_existing_mock_geo_opt_qc_energy_analysis_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            api, state_db, output_root, run_id, profile_path, data_root = _setup_project(
                root, include_topology_evidence=True,
            )
            try:
                factory = f"{__name__}:build_test_integration"
                planned, code = _run_cli([
                    "project", "plan", run_id, "--state-db", str(state_db),
                    "--output-root", str(output_root), "--project-profile", str(profile_path),
                    "--integration-factory", factory, "--data-analysis-project-root", str(data_root),
                ])
                self.assertEqual(code, 0)
                self.assertEqual(planned["planning_status"], "READY")
                self.assertFalse(planned["calculation_plan_created"])
                self.assertFalse(planned["workflow_created"])
                bundle_path = Path(planned["files"]["planning_bundle.json"])
                bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
                validate_bundle(bundle)
                example_target = os.environ.get("PLANNING_BUNDLE_EXAMPLE_PATH")
                if example_target:
                    example_path = Path(example_target)
                    example_path.parent.mkdir(parents=True, exist_ok=True)
                    example_path.write_text(
                        json.dumps(bundle, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                        encoding="utf-8",
                    )
                artifact_ref = bundle["model_recipes"][0]["input_artifact_refs"][0]
                self.assertEqual(artifact_ref["object_id"], "registered-structure-001")
                self.assertEqual(artifact_ref["sha256"], _sha(data_root / "input_structure.extxyz"))
                self.assertEqual(bundle["execution_plan"]["backend"]["backend_id"], "mock")
                resource_profile = bundle["execution_plan"]["resource_profile"]
                self.assertEqual(resource_profile["status"], "MOCK_ONLY")
                self.assertFalse(resource_profile["verified_profile"])
                self.assertFalse(resource_profile["real_execution_preflight_allowed"])
                for field in (
                    "nodes", "cpu_cores", "mpi_ranks", "openmp_threads", "gpu_count",
                    "gpu_model", "memory_bytes", "walltime_seconds", "scratch_bytes",
                ):
                    self.assertEqual(resource_profile["values"][field]["status"], "NOT_APPLICABLE")
                    self.assertIsNone(resource_profile["values"][field]["value"])
                self.assertEqual(bundle["method_plan"]["execution_mode"], "mock")
                self.assertFalse(bundle["method_plan"]["runtime_version_verified"])
                self.assertFalse(bundle["method_plan"]["real_execution_preflight_allowed"])
                method_fields = bundle["method_plan"]["agent_a_field_records"]
                required_source_fields = (
                    "xc_functional", "basis_set", "pseudopotential", "basis_file_name",
                    "potential_file_name", "kind_definitions", "cutoff_ry", "rel_cutoff_ry",
                    "scf.method", "scf.eps_scf", "scf.max_scf", "charge", "multiplicity",
                    "uks", "poisson_solver", "cell_periodicity", "poisson_periodicity",
                    "center_coordinates", "software_version",
                )
                for field_name in required_source_fields:
                    self.assertIn(field_name, method_fields)
                    record = method_fields[field_name]
                    for key in ("value", "provenance", "source_ref", "rationale",
                                "applicability", "uncertainty", "approval_required", "status"):
                        self.assertIn(key, record)
                    self.assertTrue(record["source_ref"])
                self.assertEqual(method_fields["cell_periodicity"]["source_ref"],
                                 "artifact-" + artifact_ref["sha256"][:16])
                self.assertEqual(method_fields["poisson_periodicity"]["value"], "NONE")

                repeated, repeated_code = _run_cli([
                    "project", "plan", run_id, "--state-db", str(state_db),
                    "--output-root", str(output_root), "--project-profile", str(profile_path),
                    "--integration-factory", factory, "--data-analysis-project-root", str(data_root),
                ])
                self.assertEqual(repeated_code, 0)
                self.assertTrue(repeated["idempotent_reuse"])
                self.assertEqual(repeated["bundle_sha256"], planned["bundle_sha256"])

                # A newly supplied independent runtime observation changes the
                # frozen Planning input fingerprint and cannot reuse the old Bundle.
                fingerprint_guard = ProjectPipeline(state_db, output_root)
                try:
                    with self.assertRaisesRegex(FileExistsError, "planning input changed"):
                        fingerprint_guard.plan_scientific(
                            run_id, profile_path=profile_path, data_analysis_api=api,
                            data_analysis_project_root=data_root,
                            runtime_verified_version="2025.2",
                        )
                finally:
                    fingerprint_guard.close()

                original_profile_text = profile_path.read_text(encoding="utf-8")
                changed_profile = json.loads(original_profile_text)
                changed_profile["scientific_planning"]["title"] += " source-changed"
                profile_path.write_text(
                    json.dumps(changed_profile, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                guard = ProjectPipeline(state_db, output_root)
                try:
                    with self.assertRaisesRegex(FileExistsError, "changed after"):
                        guard.plan_scientific(
                            run_id, profile_path=profile_path, data_analysis_api=api,
                            data_analysis_project_root=data_root,
                        )
                    unchanged_bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
                    self.assertEqual(
                        unchanged_bundle["planning_metadata"]["object_sha256"],
                        planned["bundle_sha256"],
                    )
                finally:
                    guard.close()
                    profile_path.write_text(original_profile_text, encoding="utf-8")

                candidate_id = planned["candidate_id"]
                approved, _ = _run_cli([
                    "project", "approve", run_id, "--state-db", str(state_db),
                    "--output-root", str(output_root), "--candidate-id", candidate_id,
                    "--approver", "synthetic-test-owner", "--approve",
                ])
                self.assertEqual(approved["approval_status"], "APPROVED")
                self.assertEqual(approved["artifact_id"], "registered-structure-001")

                completed, _ = _run_cli([
                    "project", "resume", run_id, "--state-db", str(state_db),
                    "--output-root", str(output_root), "--mode", "mock",
                    "--integration-factory", factory,
                ])
                self.assertEqual(completed["status"], "COMPLETED")
                self.assertEqual([item["status"] for item in completed["stages"]], ["COMPLETED"] * 11)
                report, _ = _run_cli([
                    "project", "report", run_id, "--state-db", str(state_db),
                    "--output-root", str(output_root),
                ])
                self.assertEqual(report["project_status"], "COMPLETED")
                self.assertEqual(
                    [item["operation"] for item in report["workflow"]["tasks"]],
                    ["cp2k.geo_opt", "cp2k.energy"],
                )
                geo_payload = json.loads(report["workflow"]["tasks"][0]["result_json"])
                self.assertEqual(geo_payload["qc"]["qc_evidence_mode"],
                                 "MOCK_ADAPTER_SYNTHETIC_EVIDENCE_NOT_SCIENTIFIC_VALIDATION")
                self.assertIn("agent_a_qc", geo_payload["qc"])
                energy_payload = json.loads(report["workflow"]["tasks"][1]["result_json"])
                self.assertTrue(energy_payload["analysis_run_id"])
                self.assertTrue(energy_payload["evidence_package_id"])
                self.assertEqual(report["scientific_planning_bundle"]["planning_metadata"]["object_sha256"],
                                 planned["bundle_sha256"])
                calculation_plan = json.loads((output_root / run_id / "calculation_plan.json").read_text(encoding="utf-8"))
                self.assertEqual(calculation_plan["structure"]["artifact_id"], "registered-structure-001")
                self.assertEqual(calculation_plan["structure"]["sha256"], _sha(data_root / "input_structure.extxyz"))
                self.assertEqual(calculation_plan["execution"]["backend"], "mock")
                self.assertIn("method_parameter_provenance", calculation_plan["metadata"])
                from pipeline_contracts.calculation_plan import CalculationPlan
                runtime_plan_sha = CalculationPlan.from_mapping(calculation_plan).sha256
                frozen_plan = report["scientific_calculation_plan"]
                self.assertEqual(frozen_plan["runtime_projection"]["payload_sha256"], runtime_plan_sha)
                self.assertEqual(frozen_plan["sha256"], frozen_plan["planning_metadata"]["object_sha256"])
                self.assertEqual(calculation_plan["metadata"]["execution_mode"], "mock")
                self.assertEqual(calculation_plan["metadata"]["planning_scope"], "MOCK_ONLY")
                self.assertFalse(calculation_plan["metadata"]["real_execution_preflight_allowed"])
                mock_resources = calculation_plan["execution"]["resources"]
                self.assertEqual(mock_resources["planning_scope"], "MOCK_ONLY")
                self.assertTrue(mock_resources["mock_only"])
                self.assertFalse(mock_resources["real_execution_preflight_allowed"])
                self.assertIsNone(mock_resources["allocation"])
                self.assertFalse(mock_resources["resource_estimate_available"])
                self.assertEqual(frozen_plan["approval_refs"][0]["object_id"], approved["candidate_id"])
                self.assertEqual(len(api.analysis_runs), 1)
                self.assertEqual(len(api.evidence_packages), 1)
                self.assertTrue(api.registered)

                # Export a complete, immutable synthetic E2E example only after
                # approval, CalculationPlan freeze, Mock execution and final report.
                # The original pre-approval PlanningBundle is copied unchanged.
                if example_target:
                    example_root = Path(example_target).parent
                    example_root.mkdir(parents=True, exist_ok=True)
                    object_root = example_root / "planning_objects"
                    object_root.mkdir(parents=True, exist_ok=True)
                    for object_name, object_path in planned["files"].items():
                        source_path = Path(object_path)
                        self.assertTrue(source_path.is_file(), object_path)
                        shutil.copy2(source_path, object_root / source_path.name)

                    approval_path = output_root / run_id / "approval" / "approval_record.json"
                    final_plan_path = output_root / run_id / "calculation_plan.json"
                    self.assertTrue(approval_path.is_file())
                    self.assertTrue(final_plan_path.is_file())
                    example_documents = {
                        "approval_record.json": json.loads(approval_path.read_text(encoding="utf-8")),
                        "scientific_calculation_plan.json": frozen_plan,
                        "calculation_plan.json": calculation_plan,
                        "mock_resume_result.json": completed,
                        "final_report.json": report,
                    }
                    for name, document in example_documents.items():
                        (example_root / name).write_text(
                            json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                            encoding="utf-8",
                        )
                    example_manifest = {
                        "example_type": "SYNTHETIC_E2E_FULL_MOCK_CLOSED_LOOP",
                        "project_run_id": run_id,
                        "bundle_id": bundle["bundle_id"],
                        "planning_bundle_sha256": planned["bundle_sha256"],
                        "calculation_plan_id": calculation_plan["plan_id"],
                        "calculation_plan_sha256": runtime_plan_sha,
                        "frozen_calculation_plan_sha256": frozen_plan["sha256"],
                        "model_approval_candidate_id": approved["candidate_id"],
                        "approved_structure_artifact_id": approved["artifact_id"],
                        "approved_structure_sha256": approved["structure_sha256"],
                        "workflow_run_id": completed.get("workflow_run_id"),
                        "workflow_operations": [item["operation"] for item in report["workflow"]["tasks"]],
                        "project_status": report["project_status"],
                        "execution_mode": "mock",
                        "qc_evidence_mode": geo_payload["qc"]["qc_evidence_mode"],
                        "analysis_run_id": energy_payload["analysis_run_id"],
                        "evidence_package_id": energy_payload["evidence_package_id"],
                    }
                    (example_root / "example_manifest.json").write_text(
                        json.dumps(example_manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                        encoding="utf-8",
                    )
            finally:
                _CURRENT_API = None

    def test_e2e_2_missing_electronic_state_blocks_without_calculation_plan_or_workflow_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            api, state_db, output_root, run_id, profile_path, data_root = _setup_project(
                root, omit_multiplicity=True
            )
            try:
                pipeline = ProjectPipeline(state_db, output_root)
                try:
                    planned = pipeline.plan_scientific(
                        run_id, profile_path=profile_path, data_analysis_api=api,
                        data_analysis_project_root=data_root,
                    )
                    self.assertEqual(planned["planning_status"], "BLOCKED")
                    multiplicity_gap = next(
                        item for item in planned["missing_items"]
                        if item["field_path"] == "model_recipe.electronic_state.multiplicity"
                    )
                    self.assertTrue(multiplicity_gap["related_evidence_refs"])
                    self.assertTrue(any(
                        ref["locator"]["kind"] in {"paragraph", "table"}
                        and "word/document.xml#" in ref["locator"]["value"]
                        for ref in multiplicity_gap["related_evidence_refs"]
                    ))
                    run_count = pipeline.store._db.execute(
                        "SELECT COUNT(*) AS n FROM workflow_runs"
                    ).fetchone()["n"]
                    self.assertEqual(run_count, 0)
                    self.assertEqual(
                        pipeline.lifecycle.stage(run_id, "MODEL_GENERATE")["status"], "BLOCKED"
                    )
                    run_root = pipeline._run_root(run_id)
                    self.assertFalse((run_root / "calculation_plan.json").exists())
                    self.assertFalse((run_root / "model_spec_bundle.json").exists())
                    self.assertFalse((run_root / "model_pipeline_result.json").exists())
                    self.assertFalse(pipeline.lifecycle.stage(run_id, "CALCULATION_PLAN")["outputs"])
                finally:
                    pipeline.close()
            finally:
                _CURRENT_API = None

    def test_e2e_3_real_packmol_and_ase_idpp_preserve_states_and_artifact_sha(self):
        if shutil.which("packmol") is None:
            self.fail("Packmol must be installed in the contract-test runner; this E2E is not a mock")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            solute = _write_extxyz(root / "solute.extxyz", atoms=[("Cu", (6.0, 6.0, 6.0))])
            solvent = _write_extxyz(root / "water.extxyz", cell=5.0,
                                    atoms=[("O", (0.0, 0.0, 0.0)), ("H", (0.96, 0.0, 0.0)),
                                           ("H", (-0.24, 0.93, 0.0))])
            solute_spec = {"path": str(solute), "sha256": _sha(solute),
                           "artifact_id": "registered-solute-001", "artifact_sha256": _sha(solute)}
            solvent_spec = {"path": str(solvent), "sha256": _sha(solvent),
                            "artifact_id": "registered-water-001", "artifact_sha256": _sha(solvent)}
            invalid_dir = root / "invalid-packmol-output"
            invalid = MODEL_PLUGIN_REGISTRY.invoke("build_explicit_solvent_box", {"recipe": {"solvents": []}},
                                           invalid_dir)
            self.assertEqual(invalid["status"], "NEEDS_DECISION")
            self.assertFalse(invalid_dir.exists())

            packed_dir = root / "packmol-output"
            packed = run_structure_plugin("build_explicit_solvent_box", {
                "recipe": {
                    "solute": solute_spec,
                    "solvents": [{"id": "water", **solvent_spec, "count": 2}],
                    "box": {"bounds_angstrom": [[0, 0, 0], [12, 12, 12]],
                            "pbc": [False, False, False]},
                    "distance_tolerance_angstrom": 2.0, "random_seed": 20261128,
                    "output_format": "extxyz",
                    "validation": {"minimum_inter_molecular_distance_angstrom": 1.0},
                    "timeout_seconds": 120,
                }
            }, packed_dir)
            self.assertEqual(packed["status"], "VALIDATED_INITIAL_STRUCTURE")
            self.assertEqual(packed["equilibration_status"], "PACKED_NOT_EQUILIBRATED")
            packed_artifact = next(item for item in packed["artifacts"]
                                   if item["path"].endswith("structure.extxyz"))
            packed_path = packed_dir / packed_artifact["path"]
            packed_sha = _sha(packed_path)
            self.assertEqual(packed_artifact["sha256"], packed_sha)

            api = PlanningFakeDataAnalysis()
            registered = api.register_derived_artifact(
                str(root), packed_path, source_artifact_ids=["registered-solute-001", "registered-water-001"],
                format_id="extxyz", provenance={"plugin": "explicit_solvent_packmol",
                                                "equilibration_status": "PACKED_NOT_EQUILIBRATED"},
            )
            loaded = run_structure_plugin("load_structure_model", {"source": {
                "path": str(packed_path), "sha256": packed_sha,
                "artifact_id": registered["artifact_id"], "artifact_sha256": packed_sha,
            }})
            recipe, gaps = compile_model_recipe({
                "model": {
                    "model_type": "EXPLICIT_SOLVENT",
                    "electronic_state": {"charge": 0, "multiplicity": 1, "spin_label": "SINGLET"},
                    "target_definition": {"scientific_role": "explicit solvent preparation fixture",
                                          "model_origin": "GENERATED"},
                    "structure_artifact": {"artifact_id": registered["artifact_id"], "sha256": packed_sha},
                    "topology": {"representation": "explicit_molecule_instances",
                                 "molecule_id_array": "molecule_id",
                                 "molecule_type_array": "molecule_type"},
                    "validation_contract": {"equilibration_status": "PACKED_NOT_EQUILIBRATED"},
                },
                "structure_plugin": {"operation": "build_explicit_solvent_box"},
            }, loaded, [{
                "evidence_id": "artifact-" + packed_sha[:16], "source_type": "artifact",
                "source_sha256": packed_sha, "locator": {"kind": "file", "value": "packed"},
            }], {}, plugin_result=packed)
            self.assertFalse(gaps)
            self.assertEqual(recipe["input_artifact_refs"][0]["object_id"], registered["artifact_id"])
            self.assertEqual(recipe["input_artifact_refs"][0]["sha256"], packed_sha)
            self.assertEqual(recipe["validation_contract"]["equilibration_status"],
                             "PACKED_NOT_EQUILIBRATED")
            self.assertEqual(recipe["plugin_id"], packed["plugin"])
            self.assertEqual(
                recipe["plugin_version"], packed["packmol"]["version"]["version"]
            )
            self.assertEqual(
                recipe["validation_contract"]["structure_plugin"]["plugin_provenance"]["packmol_version"],
                packed["provenance"]["packmol_version"],
            )
            self.assertEqual(recipe["input_artifact_refs"][0]["sha256"], packed_sha)
            self.assertEqual(len(recipe["source_artifact_refs"]), 2)
            self.assertEqual(
                {item["object_id"] for item in recipe["source_artifact_refs"]},
                {"registered-solute-001", "registered-water-001"},
            )
            self.assertEqual(
                recipe["construction_steps"][0]["parameters"]["plugin_execution"]["output_artifacts"],
                packed["artifacts"],
            )
            self.assertNotEqual(recipe["status"], "APPROVED")

            initial = _write_extxyz(root / "initial.extxyz", cell=10.0,
                                    atoms=[("H", (1.0, 1.0, 1.0)), ("H", (2.0, 1.0, 1.0))])
            final = _write_extxyz(root / "final.extxyz", cell=10.0,
                                  atoms=[("H", (1.0, 1.0, 1.0)), ("H", (2.0, 2.0, 1.0))])
            neb_invalid_dir = root / "invalid-neb-output"
            neb_invalid = run_structure_plugin("build_neb_initial_path", {
                "initial_structure": {"path": str(initial), "sha256": _sha(initial)},
                "final_structure": {"path": str(final), "sha256": _sha(final)},
                "recipe": {},
            }, neb_invalid_dir)
            self.assertEqual(neb_invalid["status"], "NEEDS_DECISION")
            self.assertFalse(neb_invalid_dir.exists())

            neb_dir = root / "neb-output"
            neb = run_structure_plugin("build_neb_initial_path", {
                "initial_structure": {"path": str(initial), "sha256": _sha(initial),
                                      "artifact_id": "registered-neb-initial",
                                      "artifact_sha256": _sha(initial)},
                "final_structure": {"path": str(final), "sha256": _sha(final),
                                    "artifact_id": "registered-neb-final",
                                    "artifact_sha256": _sha(final)},
                "recipe": {
                    "atom_mapping_initial_to_final": [0, 1], "number_of_images": 3,
                    "endpoint_context": {
                        "initial": {"charge": 0, "spin_multiplicity": 1, "method_fingerprint": {
                            "engine": "synthetic-no-calculator",
                            "xc": "PBE", "basis": "TEST_ONLY", "fingerprint_version": 1,
                        }, "constraints": []},
                        "final": {"charge": 0, "spin_multiplicity": 1, "method_fingerprint": {
                            "engine": "synthetic-no-calculator",
                            "xc": "PBE", "basis": "TEST_ONLY", "fingerprint_version": 1,
                        }, "constraints": []},
                    },
                    "idpp": {"steps": 5, "fmax_angstrom_per_step": 0.1, "mic": False},
                    "validation": {"minimum_pair_distance_angstrom": 0.5},
                },
            }, neb_dir)
            self.assertEqual(neb["status"], "INITIAL_PATH_READY_FOR_REVIEW", neb)
            path_artifact = next(item for item in neb["artifacts"]
                                 if item["path"].endswith("initial_path.extxyz"))
            path_file = neb_dir / path_artifact["path"]
            path_sha = _sha(path_file)
            self.assertEqual(path_artifact["sha256"], path_sha)
            path_registered = api.register_derived_artifact(
                str(root), path_file, source_artifact_ids=["registered-neb-initial", "registered-neb-final"],
                format_id="extxyz", provenance={"plugin": "ase_idpp",
                                                "status": "INITIAL_PATH_READY_FOR_REVIEW"},
            )
            path_mapping = run_structure_plugin("load_structure_model", {"source": {
                "path": str(path_file), "sha256": path_sha,
                "artifact_id": path_registered["artifact_id"], "artifact_sha256": path_sha,
            }})
            path_recipe, path_gaps = compile_model_recipe({
                "model": {
                    "model_type": "TRANSITION_STATE_PATH",
                    "electronic_state": {"charge": 0, "multiplicity": 1, "spin_label": "SINGLET"},
                    "target_definition": {"scientific_role": "initial path generation fixture",
                                          "model_origin": "GENERATED"},
                    "structure_artifact": {"artifact_id": path_registered["artifact_id"], "sha256": path_sha},
                    "topology": {"representation": "explicit_atom_mapping",
                                 "mapping": [0, 1]},
                    "validation_contract": {"plugin_status": "INITIAL_PATH_READY_FOR_REVIEW"},
                },
                "structure_plugin": {"operation": "build_neb_initial_path"},
            }, path_mapping, [{
                "evidence_id": "artifact-" + path_sha[:16], "source_type": "artifact",
                "source_sha256": path_sha, "locator": {"kind": "file", "value": "initial-path"},
            }], {}, plugin_result=neb)
            self.assertFalse(path_gaps)
            self.assertEqual(path_recipe["input_artifact_refs"][0]["object_id"],
                             path_registered["artifact_id"])
            self.assertEqual(path_recipe["input_artifact_refs"][0]["sha256"], path_sha)
            self.assertEqual(
                {item["object_id"] for item in path_recipe["source_artifact_refs"]},
                {"registered-neb-initial", "registered-neb-final"},
            )
            self.assertEqual(path_recipe["plugin_id"], neb["plugin"])
            self.assertEqual(path_recipe["plugin_version"], neb["interpolation"]["ase_version"])
            self.assertEqual(path_recipe["validation_contract"]["structure_plugin"]["status"],
                             "INITIAL_PATH_READY_FOR_REVIEW")
            self.assertNotEqual(path_recipe["status"], "APPROVED")

            neb_route = engine_planning({
                "engine": "cp2k", "task_type": "cp2k.neb",
                "software_version": "2025.2", "runtime_version_verified": False,
            })["capability_route"]
            self.assertEqual(neb_route["integration_status"], "PLANNABLE_ONLY")
            self.assertFalse(neb_route["can_enter_real_preflight"])
            self.assertFalse((root / "workflow_runs").exists())


    def test_e2e_4_unregistered_backend_blocks_schema_valid_bundle_without_runtime(self):
        global _CURRENT_API
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            api, state_db, output_root, run_id, profile_path, data_root = _setup_project(root)
            profile = json.loads(profile_path.read_text(encoding="utf-8"))
            profile["scientific_planning"]["execution"]["backend"] = "orca"
            profile_path.write_text(
                json.dumps(profile, ensure_ascii=False, sort_keys=True, indent=2),
                encoding="utf-8",
            )
            try:
                factory = f"{__name__}:build_test_integration"
                planned, _ = _run_cli([
                    "project", "plan", run_id, "--state-db", str(state_db),
                    "--output-root", str(output_root), "--project-profile", str(profile_path),
                    "--integration-factory", factory,
                    "--data-analysis-project-root", str(data_root),
                ])
                self.assertEqual(planned["planning_status"], "BLOCKED")
                self.assertFalse(planned["workflow_created"])
                self.assertFalse(planned["calculation_plan_created"])
                self.assertIsNone(planned["candidate_id"])
                self.assertTrue(any(
                    item.get("code") == "EXECUTION_BACKEND_UNREGISTERED"
                    for item in planned["missing_items"]
                ))

                bundle = json.loads(
                    Path(planned["files"]["planning_bundle.json"]).read_text(encoding="utf-8")
                )
                method_plan = bundle["method_plan"]
                execution_plan = bundle["execution_plan"]
                self.assertEqual(bundle["planning_metadata"]["planning_status"], "BLOCKED")
                self.assertIsNone(execution_plan["backend"])
                self.assertEqual(execution_plan["planning_metadata"]["planning_status"], "BLOCKED")
                self.assertNotIn("execution_mode", method_plan)
                self.assertNotIn("planning_scope", method_plan)
                self.assertNotIn("execution_mode", execution_plan)
                self.assertNotIn("planning_scope", execution_plan)
                self.assertFalse(method_plan["real_execution_preflight_allowed"])
                self.assertFalse(execution_plan["real_execution_preflight_allowed"])
                self.assertFalse((root / "workflow_runs").exists())
            finally:
                _CURRENT_API = None


    def test_e2e_5_real_preflight_requires_source_backed_software_version(self):
        global _CURRENT_API
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            api, state_db, output_root, run_id, profile_path, data_root = _setup_project(root)
            profile = json.loads(profile_path.read_text(encoding="utf-8"))
            method = profile["scientific_planning"]["method"]
            method["approved"] = False
            method.pop("approved_profile_fields", None)
            profile["scientific_planning"]["execution"]["backend"] = "cp2k"
            profile_path.write_text(
                json.dumps(profile, ensure_ascii=False, sort_keys=True, indent=2),
                encoding="utf-8",
            )
            pipeline = ProjectPipeline(state_db, output_root)
            try:
                planned = pipeline.plan_scientific(
                    run_id, profile_path=profile_path, data_analysis_api=api,
                    data_analysis_project_root=data_root,
                    runtime_verified_version="2025.2",
                )
                bundle = json.loads(
                    Path(planned["files"]["planning_bundle.json"]).read_text(encoding="utf-8")
                )
                method_plan = bundle["method_plan"]
                execution_plan = bundle["execution_plan"]
                route = method_plan["parameters"]["software_compatibility"]["value"]

                # The declared version and observed runtime string match, but the
                # declared version has no resolved source ref: the gate must remain closed.
                self.assertEqual(method_plan["agent_a_field_records"]["software_version"]["status"], "MISSING")
                self.assertFalse(route["software_version_source_backed"])
                self.assertFalse(route["can_enter_real_preflight"])
                self.assertFalse(method_plan["real_execution_preflight_allowed"])
                self.assertFalse(execution_plan["real_execution_preflight_allowed"])
                self.assertEqual(bundle["planning_metadata"]["planning_status"], "BLOCKED")
                self.assertFalse(planned["workflow_created"])
                self.assertFalse(planned["calculation_plan_created"])
            finally:
                if pipeline is not None:
                    pipeline.close()
                _CURRENT_API = None


class TestScientificReasoningVerticalSliceE2E(unittest.TestCase):
    def test_project_run_research_dossier_approval_child_t1_handoff_fails_closed_without_sibling_adapter(self):
        """Actual ProjectPipeline/WorkflowStore lifecycle; all literature, Skill and Data_analysis adapters are synthetic."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target_field = "method.dispersion"
            issue = {
                "code": "METHOD_PARAMETER_MISSING",
                "field_path": target_field,
                "status": "UNRESOLVED",
                "message": "The Project Run has not selected between two declared synthetic dispersion policies.",
                "evidence_ids": [],
            }
            api, state_db, output_root, run_id, profile_path, data_root = _setup_project(root)
            profile = json.loads(profile_path.read_text(encoding="utf-8"))
            planning = profile["scientific_planning"]
            planning["scientific_decisions"] = [{
                "field_path": target_field,
                "declared_by": "synthetic vertical-slice acceptance fixture",
                "options": [
                    {
                        "option_id": "option-a", "label": "Policy A — no dispersion correction",
                        "value": "NONE", "definition": "Synthetic option A for testing approval lineage.",
                        "pros": ["A stated synthetic advantage"], "cons": ["A stated synthetic limitation"],
                        "risks": ["Synthetic method-applicability uncertainty"],
                        "downstream_impacts": ["Changes the approved dispersion field"],
                    },
                    {
                        "option_id": "option-b", "label": "Policy B — D3(BJ)",
                        "value": "D3BJ", "definition": "Synthetic option B for testing approval lineage.",
                        "pros": ["A second stated synthetic advantage"], "cons": ["A second stated limitation"],
                        "risks": ["Synthetic transferability uncertainty"],
                        "downstream_impacts": ["Changes the approved dispersion field"],
                    },
                ],
            }]
            profile_path.write_text(
                json.dumps(profile, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                encoding="utf-8",
            )

            pipeline = ProjectPipeline(state_db, output_root)
            try:
                _declare_scientific_decision_gap(pipeline, run_id, issue)
                # Confirm that the parent is a real persisted Project Run and that
                # its original Planning Bundle exists before research starts.
                parent_info = pipeline.lifecycle.run_info(run_id)
                parent_manifest = parent_info["manifest"]
                parent_source_sha = parent_manifest["source_document"]["sha256"]
                parent_source = Path(
                    pipeline.lifecycle.stage(run_id, "DOCX_INGEST")["outputs"]["source_docx"]
                )
                self.assertEqual(_sha(parent_source), parent_source_sha)
                self.assertEqual(
                    pipeline.lifecycle.stage(run_id, "EVIDENCE_REVIEW")["status"], "BLOCKED"
                )
                parent_plan = pipeline.plan_scientific(
                    run_id, profile_path=profile_path, data_analysis_api=api,
                    data_analysis_project_root=data_root,
                )
                parent_bundle_path = Path(parent_plan["files"]["planning_bundle.json"])
                self.assertTrue(parent_bundle_path.is_file())
                parent_bundle_sha = _sha(parent_bundle_path)

                records = [
                    {
                        "record_id": "synthetic-paper-support-001",
                        "database": "openalex", "doi": "10.1234/synthetic.support",
                        "title": "Synthetic Study Supporting Policy B",
                        "authors": ["Synthetic Author A"], "year": 2024,
                        "publisher": "Synthetic Publisher", "work_type": "journal-article",
                        "abstract": "SYNTHETIC ABSTRACT: a model system reports an outcome compatible with policy B.",
                        "source_url": "https://doi.org/10.1234/synthetic.support",
                    },
                    {
                        "record_id": "synthetic-paper-challenge-002",
                        "database": "openalex", "doi": "10.1234/synthetic.challenge",
                        "title": "Synthetic Study Challenging Policy B",
                        "authors": ["Synthetic Author B"], "year": 2025,
                        "publisher": "Synthetic Publisher", "work_type": "journal-article",
                        "abstract": "SYNTHETIC ABSTRACT: a second model system reports a conflicting outcome for policy B.",
                        "source_url": "https://doi.org/10.1234/synthetic.challenge",
                    },
                ]

                def synthetic_search(query, databases, *, max_records, max_calls):
                    return [dict(item) for item in records], [{
                        "database": "SYNTHETIC_FIXTURE", "query": query,
                        "status": "COMPLETE", "returned_count": len(records),
                        "fixture": True,
                    }]

                def synthetic_crossref(url):
                    for record in records:
                        if url.rstrip("/").endswith(record["doi"]):
                            return {"message": {
                                "title": [record["title"]],
                                "URL": record["source_url"],
                                "update-to": [],
                            }}
                    raise AssertionError("Unexpected non-fixture metadata URL: " + url)

                # The fake registry contains a synthetic original MAIN source.
                # It is not a downloaded or scientifically interpreted publication.
                raw_source_path = root / "data" / "synthetic-main-source.pdf"
                raw_source_path.parent.mkdir(parents=True, exist_ok=True)
                raw_source_path.write_bytes(
                    b"%PDF-1.4\n% SYNTHETIC FIXTURE ONLY\n"
                    b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
                    b"2 0 obj << /Type /Pages /Kids [] /Count 0 >> endobj\n%%EOF\n"
                )
                raw_source_sha = _sha(raw_source_path)
                api.files["synthetic-raw-main"] = raw_source_path.resolve()
                support_record = records[0]
                synthetic_acquisition_record = {
                    "doi": support_record["doi"],
                    "record_id": support_record["record_id"],
                    "title": support_record["title"],
                    "authors": support_record["authors"],
                    "year": support_record["year"],
                    "publication_version": "SYNTHETIC-FIXTURE-v1",
                    "status": "FULL_TEXT_ONLY",
                    "source_package_status": "REGISTERED",
                    "source_package_id": "SYNTHETIC-SOURCE-PACKAGE-001",
                    "source_package_sha256": raw_source_sha,
                    "source_url": support_record["source_url"],
                    "requires_si": False,
                    "si_dependency_status": "NOT_REQUIRED",
                    "registration": {
                        "status": "REGISTERED", "mock_only": True,
                        "original_artifacts": [{
                            "status": "REGISTERED", "role": "MAIN_PDF",
                            "doi": support_record["doi"],
                            "paper_title": support_record["title"],
                            "publication_year": support_record["year"],
                            "publication_version": "SYNTHETIC-FIXTURE-v1",
                            "source_url": support_record["source_url"],
                            "artifact_id": "synthetic-raw-main",
                            "sha256": raw_source_sha,
                            "original_name": raw_source_path.name,
                            "format_id": "pdf", "file_extension": ".pdf",
                            "mime_type": "application/pdf",
                            "verified": True, "mock": True,
                            "artifact_ref": {"source_system": "SyntheticFixture"},
                        }],
                        "artifacts": [],
                    },
                    "artifact_registration_status": "REGISTERED",
                    "diagnostics": [],
                }

                class SyntheticAcquisitionService:
                    def __init__(self, config, *, data_analysis_api, data_analysis_project_root):
                        self.config = config
                        self.data_analysis_api = data_analysis_api
                        self.data_analysis_project_root = data_analysis_project_root

                    def acquire(self, records, *, run_root, context, profile,
                                enabled_override, max_candidates, project_run_id):
                        # No cookies, browser, publisher URL, or network request is used.
                        return {
                            "status": "COMPLETE",
                            "records": [dict(synthetic_acquisition_record)],
                            "summary": {"processed": 1, "unavailable": 0, "not_implemented": 0},
                            "security": {
                                "cookie_contents_logged": False,
                                "cookie_contents_artifacted": False,
                                "daily_browser_profile_used": False,
                                "open_access_fallback_claimed": False,
                            },
                            "publisher_support_matrix": [],
                            "synthetic_fixture": True,
                        }

                def synthetic_source_package_evidence(acquisition_report, *, literature_records=()):
                    return [{
                        "evidence_id": "SYNTHETIC-FULLTEXT-PAGE-001",
                        "evidence_type": "FULL_TEXT_PAGE",
                        "paper_record_id": support_record["record_id"],
                        "doi": support_record["doi"],
                        "title": support_record["title"],
                        "authors": support_record["authors"],
                        "year": support_record["year"],
                        "source_urls": [support_record["source_url"]],
                        "source_sha256": raw_source_sha,
                        "raw_file_sha256": raw_source_sha,
                        "raw_source_artifact_id": "synthetic-raw-main",
                        "full_text_sha256": raw_source_sha,
                        "source_content_sha256": hashlib.sha256(
                            "SYNTHETIC FIXTURE PAGE — NOT A REAL PAPER".encode("utf-8")
                        ).hexdigest(),
                        "excerpt_sha256": hashlib.sha256(
                            "SYNTHETIC FIXTURE PAGE — NOT A REAL PAPER".encode("utf-8")
                        ).hexdigest(),
                        "excerpt": "SYNTHETIC FIXTURE PAGE — NOT A REAL PAPER",
                        "locator": {"kind": "page", "value": "MAIN page 1 (synthetic fixture)"},
                        "access_status": "SYNTHETIC_FIXTURE_FULL_TEXT",
                        "publication_status": "SYNTHETIC_FIXTURE",
                        "publication_reliability": "NOT_ASSESSED",
                        "study_design": "SYNTHETIC_FIXTURE",
                        "method_applicability": "NOT_ASSESSED",
                        "direct_applicability": "NOT_ASSESSED",
                        "independence": "NOT_ASSESSED",
                        "polarity": "UNASSESSED",
                        "claim": None, "claim_assessments": [],
                        "conflict_group_id": None,
                        "source_package_id": "SYNTHETIC-SOURCE-PACKAGE-001",
                        "source_package_sha256": raw_source_sha,
                        "artifact_registration_status": "REGISTERED",
                        "artifact_registration_mock_only": True,
                        "requires_si": False, "si_dependency_status": "NOT_REQUIRED",
                        "limitations": [
                            "Synthetic test-only source bytes and excerpt; no real publication was acquired or interpreted."
                        ],
                        "boundary_conditions": [],
                        "preprocessing_artifact_ids": [],
                    }]

                fixture_executor_calls = []

                def synthetic_skill_executor_fixture(*, skill_name, instructions, task, payload):
                    fixture_executor_calls.append(skill_name)
                    if skill_name == "hypothesis-generation":
                        return {"options": []}
                    if skill_name == "scientific-brainstorming":
                        return {"options": []}
                    if skill_name != "scientific-critical-thinking":
                        raise AssertionError("Unexpected Skill: " + skill_name)
                    evidence = list(payload["evidence_matrix"])
                    self.assertEqual(len(evidence), 3)
                    support_id = next(
                        item["evidence_id"] for item in evidence
                        if item.get("doi") == "10.1234/synthetic.support"
                        and item.get("locator", {}).get("kind") == "abstract"
                    )
                    challenge_id = next(
                        item["evidence_id"] for item in evidence
                        if item.get("doi") == "10.1234/synthetic.challenge"
                        and item.get("locator", {}).get("kind") == "abstract"
                    )
                    page_id = next(
                        item["evidence_id"] for item in evidence
                        if item.get("evidence_type") == "FULL_TEXT_PAGE"
                    )
                    return {
                        "recommended_option_id": "option-b",
                        "reason": "A deliberately low-confidence synthetic assessment that retains opposing evidence.",
                        "confidence": "LOW",
                        "evidence_ids": [support_id, challenge_id, page_id],
                        "option_assessments": [{
                            "option_id": "option-b",
                            "supporting_evidence_ids": [support_id, page_id],
                            "challenging_evidence_ids": [challenge_id],
                            "reason": "Both evidence directions are retained; this is not a real scientific conclusion.",
                            "uncertainties": [
                                "Both records and excerpts are synthetic test fixtures.",
                                "Only abstract-form excerpts are present; full text and method applicability are not assessed.",
                            ],
                        }],
                        "evidence_assessments": [
                            {
                                "evidence_id": support_id,
                                "claim": "the selected correction policy changes the target observable",
                                "polarity": "SUPPORTS",
                                "reason": "Synthetic supportive observation only.",
                                "limitations": ["Synthetic fixture; abstract-only excerpt."],
                                "study_design": "SYNTHETIC_FIXTURE",
                                "method_applicability": "NOT_ASSESSED",
                            },
                            {
                                "evidence_id": challenge_id,
                                "claim": "the selected correction policy changes the target observable",
                                "polarity": "CHALLENGES",
                                "reason": "Synthetic opposing observation only.",
                                "limitations": ["Synthetic fixture; abstract-only excerpt."],
                                "study_design": "SYNTHETIC_FIXTURE",
                                "method_applicability": "NOT_ASSESSED",
                            },
                            {
                                "evidence_id": page_id,
                                "claim": "the selected correction policy changes the target observable",
                                "polarity": "SUPPORTS",
                                "reason": "Synthetic package-page observation only.",
                                "limitations": ["Synthetic source bytes; not a real publication."],
                                "study_design": "SYNTHETIC_FIXTURE",
                                "method_applicability": "NOT_ASSESSED",
                            },
                        ],
                    }

                synthetic_skill_executor_fixture.__pipeline_synthetic_fixture__ = True

                literature_module = "pipeline_contracts.scientific_planning.literature_engine"
                fixture_patches = (
                    patch(literature_module + "._search_with_lookup", side_effect=synthetic_search),
                    patch(literature_module + "._fetch_json", side_effect=synthetic_crossref),
                    patch(literature_module + "._fetch_text",
                          side_effect=AssertionError("Synthetic vertical slice must not fetch live full text.")),
                    patch("pipeline_contracts.literature_acquisition.acquisition_service.LiteratureAcquisitionService",
                          SyntheticAcquisitionService),
                    patch("pipeline_contracts.literature_acquisition.evidence.source_package_evidence",
                          side_effect=synthetic_source_package_evidence),
                )
                literature_config_path = root / "literature-acquisition.synthetic.json"
                literature_config_path.write_text(json.dumps({
                    "enabled": True, "si_policy": "optional",
                    "artifact_format_ids": {"json": "json_records"},
                }, ensure_ascii=False, indent=2), encoding="utf-8")
                # Negative-path coverage uses a separate immutable Project Run.
                # Re-running research on the same parent after changing its evidence
                # assessment would reuse the same evidence-package identity with new
                # assessment bytes, correctly triggering immutable-write protection.
                negative_root = root / "negative-no-executor"
                negative_api, negative_state_db, negative_output_root, negative_run_id, negative_profile_path, negative_data_root = _setup_project(
                    negative_root,
                )
                negative_pipeline = ProjectPipeline(negative_state_db, negative_output_root)
                try:
                    _declare_scientific_decision_gap(negative_pipeline, negative_run_id, issue)
                finally:
                    negative_pipeline.close()
                negative_profile = json.loads(
                    negative_profile_path.read_text(encoding="utf-8")
                )
                negative_planning = negative_profile["scientific_planning"]
                negative_planning["scientific_decisions"] = [{
                    "field_path": target_field,
                    "declared_by": "synthetic vertical-slice no-executor fixture",
                    "options": [
                        {
                            "option_id": "option-a", "label": "Policy A",
                            "value": "NONE", "definition": "Synthetic option A.",
                        },
                        {
                            "option_id": "option-b", "label": "Policy B",
                            "value": "D3BJ", "definition": "Synthetic option B.",
                        },
                    ],
                }]
                negative_profile_path.write_text(
                    json.dumps(negative_profile, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                    encoding="utf-8",
                )
                negative_pipeline = ProjectPipeline(negative_state_db, negative_output_root)
                try:
                    negative_pipeline.plan_scientific(
                        negative_run_id, profile_path=negative_profile_path,
                        data_analysis_api=negative_api,
                        data_analysis_project_root=negative_data_root,
                    )
                finally:
                    negative_pipeline.close()

                integration_holder = {
                    "skill_executor": None, "api": negative_api,
                    "data_root": negative_data_root,
                }

                def synthetic_integration_factory(
                    factory_ref, *, project_root, run_root, factory_options,
                ):
                    self.assertEqual(factory_ref, "synthetic-test:integration-factory")
                    return {
                        "data_analysis_api": integration_holder["api"],
                        "data_analysis_project_root": integration_holder["data_root"],
                        "skill_executor": integration_holder["skill_executor"],
                    }

                negative_research_cli = [
                    "project", "research", negative_run_id,
                    "--state-db", str(negative_state_db),
                    "--output-root", str(negative_output_root),
                    "--project-profile", str(negative_profile_path),
                    "--integration-factory", "synthetic-test:integration-factory",
                    "--data-analysis-project-root", str(negative_data_root),
                    "--allow-external-ai",
                ]
                positive_research_cli = [
                    "project", "research", run_id,
                    "--state-db", str(state_db),
                    "--output-root", str(output_root),
                    "--project-profile", str(profile_path),
                    "--integration-factory", "synthetic-test:integration-factory",
                    "--data-analysis-project-root", str(data_root),
                    "--literature-config", str(literature_config_path),
                    "--allow-external-ai",
                ]

                # Route both standard CLI paths through a test-only integration factory.
                # The negative run has no executor/no full-text acquisition; the positive
                # run has explicit local-evidence consent and synthetic acquisition.
                pipeline.close()
                pipeline = None
                with fixture_patches[0], fixture_patches[1], fixture_patches[2], fixture_patches[3], fixture_patches[4], patch(
                    "pipeline_contracts.project_pipeline.load_integration_factory",
                    side_effect=synthetic_integration_factory,
                ):
                    unassessed_result, _ = _run_cli(negative_research_cli)
                    reader = ProjectPipeline(negative_state_db, negative_output_root)
                    try:
                        unassessed_dossier = reader.scientific_decisions(negative_run_id)
                    finally:
                        reader.close()
                    self.assertEqual(unassessed_dossier["approval_state"], "PENDING")
                    unassessed_target = next(
                        item for item in unassessed_dossier["decisions"]
                        if item["subject"] == target_field
                    )
                    self.assertEqual(
                        unassessed_target["assessment"]["status"],
                        "NO_RECOMMENDATION_INSUFFICIENT_EVIDENCE",
                    )
                    self.assertIsNone(unassessed_target["assessment"]["option_id"])

                    integration_holder["api"] = api
                    integration_holder["data_root"] = data_root
                    integration_holder["skill_executor"] = synthetic_skill_executor_fixture
                    # Local full-text evidence is excluded by default. This test
                    # explicitly opts in only for the positive synthetic evaluation.
                    result, _ = _run_cli(
                        positive_research_cli + ["--allow-local-evidence-to-external-ai"]
                    )

                pipeline = ProjectPipeline(state_db, output_root)
                dossier = pipeline.scientific_decisions(run_id)
                target_decision = next(
                    item for item in dossier["decisions"]
                    if item["subject"] == target_field
                )
                dossier_path = Path(result["json_path"])
                markdown_path = Path(result["markdown_path"])
                self.assertTrue(dossier_path.is_file())
                self.assertTrue(markdown_path.is_file())
                self.assertEqual(result["status"], "PROPOSED")
                self.assertEqual(dossier["approval_state"], "PENDING")
                self.assertEqual(target_decision["status"], "PROPOSED")
                self.assertEqual(target_decision["approval_status"], "PENDING")
                self.assertEqual(
                    target_decision["assessment"]["option_id"], "option-b",
                    msg=json.dumps({
                        "target_issue": [
                            item for item in dossier["issues"]
                            if target_field in item.get("affected_fields", [])
                        ],
                        "target_decision": target_decision,
                        "skill_trace": dossier["search"].get("skill_executor", []),
                    }, ensure_ascii=False, default=str),
                )
                self.assertEqual(target_decision["assessment"]["confidence"], "LOW")
                self.assertEqual(
                    {item["execution_class"] for item in dossier["search"]["skill_executor"]},
                    {"SYNTHETIC_FIXTURE"},
                )
                genuine_issue_count = sum(
                    item.get("classification") == "GENUINE_SCIENTIFIC_DECISION"
                    for item in dossier["issues"]
                )
                expected_skill_cycle = [
                    "hypothesis-generation", "scientific-brainstorming",
                    "scientific-critical-thinking",
                ]
                self.assertGreater(genuine_issue_count, 0)
                self.assertEqual(len(fixture_executor_calls), genuine_issue_count * 3)
                for index in range(0, len(fixture_executor_calls), 3):
                    self.assertEqual(fixture_executor_calls[index:index + 3], expected_skill_cycle)
                self.assertEqual(len(dossier["evidence_matrix"]), 3)
                evidence_ids = {item["evidence_id"] for item in dossier["evidence_matrix"]}
                self.assertTrue(all(len(item["source_content_sha256"]) == 64 for item in dossier["evidence_matrix"]))
                abstracts = [item for item in dossier["evidence_matrix"] if item["locator"]["kind"] == "abstract"]
                self.assertEqual(len(abstracts), 2)
                self.assertTrue(all(len(item["record_content_sha256"]) == 64 for item in abstracts))
                package_pages = [item for item in dossier["evidence_matrix"] if item.get("evidence_type") == "FULL_TEXT_PAGE"]
                self.assertEqual(len(package_pages), 1)
                self.assertTrue(all(item["access_status"] == "ABSTRACT_ONLY" for item in abstracts))
                self.assertTrue(all(item.get("full_text_sha256") is None for item in abstracts))
                self.assertEqual(package_pages[0]["access_status"], "SYNTHETIC_FIXTURE_FULL_TEXT")
                self.assertEqual(package_pages[0]["raw_source_artifact_id"], "synthetic-raw-main")
                self.assertTrue(package_pages[0]["limitations"])
                assessed_option = next(
                    item for item in target_decision["options"]
                    if item["option_id"] == "option-b"
                )
                support_abstract_id = next(
                    item["evidence_id"] for item in abstracts
                    if item["doi"] == "10.1234/synthetic.support"
                )
                challenge_abstract_id = next(
                    item["evidence_id"] for item in abstracts
                    if item["doi"] == "10.1234/synthetic.challenge"
                )
                supporting_ids = set(assessed_option["supporting_evidence_ids"])
                challenging_ids = set(assessed_option["challenging_evidence_ids"])
                self.assertEqual(supporting_ids, {support_abstract_id, package_pages[0]["evidence_id"]})
                self.assertEqual(challenging_ids, {challenge_abstract_id})
                self.assertEqual(supporting_ids | challenging_ids, evidence_ids)
                self.assertTrue(supporting_ids.isdisjoint(challenging_ids))
                polarity = {item["evidence_id"]: item["polarity"] for item in dossier["evidence_matrix"]}
                self.assertEqual(polarity[next(item["evidence_id"] for item in abstracts if item["doi"] == "10.1234/synthetic.support")], "SUPPORTS")
                self.assertEqual(polarity[next(item["evidence_id"] for item in abstracts if item["doi"] == "10.1234/synthetic.challenge")], "CHALLENGES")
                self.assertEqual(polarity[package_pages[0]["evidence_id"]], "SUPPORTS")
                assessment_ids = set(target_decision["assessment"]["evidence_ids"])
                self.assertEqual(assessment_ids, evidence_ids)
                self.assertEqual(len(assessment_ids), 3)
                for option in target_decision["options"]:
                    self.assertTrue(set(option["supporting_evidence_ids"]).issubset(evidence_ids))
                    self.assertTrue(set(option["challenging_evidence_ids"]).issubset(evidence_ids))

                # WorkflowStore must retain the immutable Dossier ref and Artifact metadata.
                dossier_rows = pipeline.lifecycle.research_dossiers(run_id)
                row = next(item for item in dossier_rows if item["dossier_id"] == result["dossier_id"])
                artifact_ref = row["metadata"]["dossier_artifact"]
                self.assertEqual(
                    artifact_ref["status"], "REGISTERED",
                    msg=json.dumps({
                        "dossier_artifact": artifact_ref,
                        "literature_evidence_packages": row["metadata"]["literature_evidence_packages"],
                        "raw_source_artifact_ids": row["metadata"]["raw_source_artifact_ids"],
                        "fake_registry": [
                            {
                                "artifact_id": item["artifact_id"],
                                "source_artifact_ids": item["source_artifact_ids"],
                                "metadata": item["metadata"],
                            }
                            for item in api.registered
                        ],
                    }, ensure_ascii=False, default=str),
                )
                self.assertTrue(artifact_ref["artifact_id"])
                self.assertTrue(artifact_ref["mock"])
                package_ref = row["metadata"]["literature_evidence_packages"][0]
                self.assertEqual(package_ref["status"], "REGISTERED")
                self.assertEqual(package_ref["package_id"], dossier["literature_evidence_packages"][0]["package_id"])
                self.assertTrue(package_ref["mock"])
                self.assertEqual(package_ref["parent_artifact_ids"], ["synthetic-raw-main"])
                self.assertEqual(
                    row["metadata"]["raw_source_artifact_ids"], ["synthetic-raw-main"]
                )
                resolved_package = Path(
                    api.resolve_artifact_path(str(data_root), package_ref["artifact_id"])
                )
                self.assertEqual(_sha(resolved_package), package_ref["sha256"])
                resolved_dossier = Path(api.resolve_artifact_path(str(data_root), artifact_ref["artifact_id"]))
                self.assertEqual(_sha(resolved_dossier), artifact_ref["sha256"])
                self.assertEqual(
                    set(api.registered[-1]["source_artifact_ids"]),
                    {package_ref["artifact_id"], "synthetic-raw-main"},
                )
                saved_json_sha = _sha(dossier_path)
                saved_markdown_sha = _sha(markdown_path)

                pipeline.close()
                pipeline = None
                approval_cli = [
                    "project", "approve-decision", run_id,
                    "--state-db", str(state_db),
                    "--output-root", str(output_root),
                    "--decision-id", target_decision["decision_id"],
                    "--option-id", "option-b",
                    "--approved-by", "synthetic-acceptance-user",
                    "--rationale",
                    "Explicitly approve the synthetic test option to verify the revision mechanism.",
                    "--project-profile", str(profile_path),
                    "--integration-factory", "synthetic-test:integration-factory",
                    "--data-analysis-project-root", str(data_root),
                ]
                with patch(
                    "pipeline_contracts.project_pipeline.load_integration_factory",
                    side_effect=synthetic_integration_factory,
                ):
                    approved, _ = _run_cli(approval_cli)
                pipeline = ProjectPipeline(state_db, output_root)
                child_id = approved["new_project_run_id"]
                self.assertEqual(approved["parent_project_run_id"], run_id)
                self.assertEqual(approved["decision_status"], "APPROVED")
                self.assertTrue(approved["decision_record"]["decision_record_id"])

                # Parent bytes, Manifest, Dossier and old Bundle remain immutable.
                self.assertEqual(_sha(parent_source), parent_source_sha)
                self.assertEqual(pipeline.lifecycle.manifest(run_id), parent_manifest)
                self.assertEqual(_sha(dossier_path), saved_json_sha)
                self.assertEqual(_sha(markdown_path), saved_markdown_sha)
                self.assertEqual(_sha(parent_bundle_path), parent_bundle_sha)

                child_info = pipeline.lifecycle.run_info(child_id)
                child_manifest = child_info["manifest"]
                self.assertEqual(
                    child_manifest["source_document"]["sha256"], parent_source_sha
                )
                self.assertEqual(child_manifest, parent_manifest)
                child_stage = pipeline.lifecycle.stage(child_id, "DOCX_INGEST")
                child_source = Path(child_stage["outputs"]["source_docx"])
                self.assertEqual(_sha(child_source), parent_source_sha)
                revision = json.loads(
                    (output_root / child_id / "revision.json").read_text(encoding="utf-8")
                )
                self.assertEqual(revision["parent_project_run_id"], run_id)
                self.assertEqual(revision["dossier_sha256"], dossier["dossier_sha256"])
                self.assertEqual(revision["decision_record_id"],
                                 approved["decision_record"]["decision_record_id"])

                # method.spin_resolution is a ResearchPlan/MethodPlan decision,
                # not a ModelRecipe decision for Task2. Keep it attached to the
                # exact child revision; normal Task4 planning will route it through
                # the existing Planning Core decision_overrides boundary.
                self.assertEqual(
                    approved["planning_status"], "APPROVAL_ATTACHED",
                    msg=json.dumps({
                        "planning_status": approved.get("planning_status"),
                        "child_review": {
                            "status": (approved.get("planning_revision") or {}).get("evidence_review", {}).get("status"),
                            "gate": (approved.get("planning_revision") or {}).get("evidence_review", {}).get("gate"),
                            "diagnostics": (approved.get("planning_revision") or {}).get("evidence_review", {}).get("diagnostics"),
                            "rejected_decisions": (
                                (((approved.get("planning_revision") or {}).get("evidence_review") or {}).get("package") or {})
                                .get("gate", {}).get("rejected_decisions", [])
                            ),
                        },
                    }, ensure_ascii=False, default=str),
                )
                child_model_generate = pipeline.lifecycle.stage(child_id, "MODEL_GENERATE")
                self.assertEqual(child_model_generate["status"], "PENDING")
                self.assertNotIn("planning_bundle_path", child_model_generate["outputs"])
                child_stages = {
                    item["stage"]: item for item in pipeline.lifecycle.stages(child_id)
                }
                self.assertEqual(child_stages["MODEL_APPROVAL"]["status"], "PENDING")
                self.assertEqual(child_stages["MODEL_ARTIFACT_FREEZE"]["status"], "PENDING")
                self.assertEqual(child_stages["CALCULATION_PLAN"]["status"], "PENDING")
                self.assertEqual(child_stages["WORKFLOW_EXECUTION"]["status"], "PENDING")

                records = pipeline.lifecycle.approved_scientific_decisions(run_id)
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0]["option_id"], "option-b")
                self.assertEqual(records[0]["new_project_run_id"], child_id)
                self.assertEqual(set(records[0]["evidence_ids"]), evidence_ids)
                self.assertTrue(parent_bundle_path.is_file())
                self.assertTrue((output_root / run_id / "manifest.json").is_file())

                # Export reviewable synthetic acceptance artifacts only when CI
                # supplies a destination. These are not real project/science outputs.
                export_value = os.environ.get("SCIENTIFIC_REASONING_VERTICAL_SLICE_ARTIFACT_DIR")
                if export_value:
                    export_root = Path(export_value)
                    export_root.mkdir(parents=True, exist_ok=True)
                    pipeline.close()
                    pipeline = None
                    shutil.copytree(
                        output_root / run_id, export_root / "parent_project_run",
                        dirs_exist_ok=True,
                    )
                    shutil.copytree(
                        output_root / child_id, export_root / "approved_child_project_run",
                        dirs_exist_ok=True,
                    )
                    shutil.copytree(
                        negative_output_root / negative_run_id,
                        export_root / "no_executor_project_run",
                        dirs_exist_ok=True,
                    )
                    shutil.copytree(
                        data_root / "data" / "derived" / "pipeline_literature",
                        export_root / "data_analysis_mock" / "data" / "derived" / "pipeline_literature",
                        dirs_exist_ok=True,
                    )
                    shutil.copytree(
                        data_root / "mock_data_analysis_registry",
                        export_root / "data_analysis_mock" / "mock_data_analysis_registry",
                        dirs_exist_ok=True,
                    )
                    shutil.copy2(state_db, export_root / "workflow_store.sqlite")
                    shutil.copy2(negative_state_db, export_root / "no_executor_workflow_store.sqlite")
                    shutil.copy2(raw_source_path, export_root / "synthetic-main-source.pdf")
                    shutil.copy2(profile_path, export_root / "approved_project_profile.json")
                    shutil.copy2(negative_profile_path, export_root / "no_executor_project_profile.json")
                    shutil.copy2(parent_source, export_root / "original_frozen_source.docx")
                    export_manifest = {
                        "classification": "SYNTHETIC_FIXTURE_ONLY",
                        "real_literature_acquisition": False,
                        "real_data_analysis_api": False,
                        "real_host_skill_executor": False,
                        "real_scientific_assessment": False,
                        "parent_project_run_id": run_id,
                        "approved_child_project_run_id": child_id,
                        "no_executor_project_run_id": negative_run_id,
                        "dossier_id": dossier["dossier_id"],
                        "dossier_canonical_sha256": dossier["dossier_sha256"],
                        "dossier_json_relative_path": str(dossier_path.relative_to(output_root / run_id)),
                        "dossier_markdown_relative_path": str(markdown_path.relative_to(output_root / run_id)),
                        "parent_planning_bundle_sha256": parent_bundle_sha,
                        "child_planning_handoff_status": approved["planning_status"],
                        "child_planning_handoff_stage": approved["planning_revision"]["stage"],
                        "decision_record_id": approved["decision_record"]["decision_record_id"],
                        "evidence_ids": sorted(evidence_ids),
                        "dossier_artifact": artifact_ref,
                        "literature_evidence_packages": row["metadata"]["literature_evidence_packages"],
                        "workflow_store_database": "workflow_store.sqlite",
                        "no_executor_workflow_store_database": "no_executor_workflow_store.sqlite",
                    }
                    (export_root / "SYNTHETIC_ACCEPTANCE_MANIFEST.json").write_text(
                        json.dumps(export_manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                        encoding="utf-8",
                    )
                    (export_root / "README_SYNTHETIC_ONLY.md").write_text(
                        "# Synthetic Scientific Reasoning Vertical Slice\n\n"
                        "All Project Runs, literature records, excerpts, source bytes, Skill executor "
                        "responses and Data_analysis registry rows in this archive are deterministic "
                        "test fixtures. They are not real publications, real Data_analysis Artifacts, "
                        "or scientific conclusions. The archive exists only to inspect the tested "
                        "WorkflowStore lineage, Dossier JSON/Markdown and explicit DecisionRecord. "
                        "The approved method.spin_resolution is attached to the child revision and "
                        "will be routed through the existing Planning Core during normal Task 4 planning. "
                        "The unskipped combined T1-to-T4 acceptance is maintained in "
                        "tests/scientific_planning/test_task4b_joint_e2e.py.\n",
                        encoding="utf-8",
                    )
            finally:
                if pipeline is not None:
                    pipeline.close()
                _CURRENT_API = None


if __name__ == "__main__":
    unittest.main()
