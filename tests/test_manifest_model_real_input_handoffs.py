from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Mapping

import pytest

from pipeline_contracts.model_spec_compiler import (
    PLUGIN_ID,
    PLUGIN_VERSION,
    compile_project_model_specs,
)
from pipeline_contracts.project_pipeline import ProjectPipeline
from pipeline_contracts.calculation_plan import CalculationPlan
from pipeline_contracts.cli import _project_result_exit_code

DATA_ANALYSIS_COMMIT = "1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11"
CHEM_SCI_TOOLKIT_COMMIT = "2f5a65d62529ba1477a185dd6d13c9a233fbdf06"


class FakeDataAnalysisAPI:
    """Deterministic test double for custody/control-flow tests only."""

    def __init__(self):
        self.files: dict[tuple[str, str], Path] = {}
        self.records: dict[tuple[str, str], dict[str, Any]] = {}
        self.calls: list[dict[str, Any]] = []
        self.next_id = 1

    def add_source(self, project_root: Path, artifact_id: str = "SOURCE-001") -> None:
        root = project_root.resolve()
        source = root / "data" / "original_received" / "source.txt"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("synthetic source bytes\n", encoding="utf-8")
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        record = {
            "artifact_id": artifact_id,
            "sha256": digest,
            "format_id": "text",
            "parent_artifact_ids": [],
            "custody_class": "original_as_received",
        }
        self.files[(str(root), artifact_id)] = source
        self.records[(str(root), artifact_id)] = record

    def register_derived_artifact(
        self,
        project_root: str,
        file_path: str,
        *,
        source_artifact_ids,
        format_id=None,
        provenance=None,
        **kwargs,
    ) -> dict:
        root = Path(project_root).resolve()
        path = Path(file_path).resolve(strict=True)
        path.relative_to(root / "data" / "derived")
        parent_ids = [str(item) for item in source_artifact_ids]
        for parent in parent_ids:
            if (str(root), parent) not in self.records:
                raise FileNotFoundError(f"unregistered parent Artifact: {parent}")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        artifact_id = f"ART-TEST-{self.next_id:04d}"
        self.next_id += 1
        artifact = {
            "artifact_id": artifact_id,
            "sha256": digest,
            "size_bytes": path.stat().st_size,
            "format_id": format_id,
            "parent_artifact_ids": parent_ids,
            "derived_from_artifact_ids": parent_ids,
            "custody_class": "generated",
            "provenance": dict(provenance or {}),
            "parse_status": kwargs.get("parse_status"),
        }
        self.files[(str(root), artifact_id)] = path
        self.records[(str(root), artifact_id)] = artifact
        self.calls.append({
            "project_root": str(root),
            "file_path": str(path),
            "artifact_id": artifact_id,
            "parent_artifact_ids": parent_ids,
            "format_id": format_id,
        })
        return {
            "artifact_id": artifact_id,
            "sha256": digest,
            "format_id": format_id,
            "source_locator": {"path": str(path)},
            "artifact": artifact,
        }

    def resolve_artifact_path(self, project_root: str, artifact_id: str) -> Path:
        key = (str(Path(project_root).resolve()), str(artifact_id))
        path = self.files[key]
        record = self.records[key]
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != record["sha256"]:
            raise ValueError("SHA-256 mismatch")
        return path


class FakeCP2KInputBuilder:
    instances: list["FakeCP2KInputBuilder"] = []

    def __init__(self, **kwargs):
        self.constructor_parameters = dict(kwargs)
        self.build_parameters = None
        self.__class__.instances.append(self)

    def build_finite_system(self, **kwargs) -> str:
        self.build_parameters = dict(kwargs)
        builder_run_type = str(
            kwargs.get("run_type", self.constructor_parameters.get("run_type", "GEO_OPT"))
        ).upper()
        if builder_run_type not in {"ENERGY", "ENERGY_FORCE", "GEO_OPT"}:
            raise ValueError(f"unsupported pinned Builder run_type: {builder_run_type}")
        scf_method = str(kwargs.get("scf_method", "OT")).upper()
        scf_solver = (
            [
                "      &OT",
                "        MINIMIZER DIIS",
                "        PRECONDITIONER FULL_ALL",
                "      &END OT",
            ]
            if scf_method == "OT"
            else [
                "      &DIAGONALIZATION",
                "        ALGORITHM STANDARD",
                "      &END DIAGONALIZATION",
            ]
        )
        lines = [
            "&GLOBAL",
            "  PROJECT synthetic-project",
            f"  RUN_TYPE {str(kwargs.get('run_type', 'GEO_OPT')).upper()}",
            "&END GLOBAL",
            "&FORCE_EVAL",
            "  METHOD QS",
            "  &DFT",
            f"    CHARGE {int(kwargs.get('total_charge', 0))}",
            f"    MULTIPLICITY {int(kwargs.get('multiplicity', 1))}",
            *(["    UKS TRUE"] if kwargs.get("uks") else []),
            f"    BASIS_SET_FILE_NAME {kwargs.get('basis_file_name', 'BASIS_MOLOPT')}",
            f"    POTENTIAL_FILE_NAME {kwargs.get('potential_file_name', 'GTH_POTENTIALS')}",
            "    &MGRID",
            f"      CUTOFF {float(kwargs.get('cutoff_ry', 500.0)):g}",
            f"      REL_CUTOFF {float(kwargs.get('rel_cutoff_ry', 60.0)):g}",
            "    &END MGRID",
            "    &SCF",
            f"      EPS_SCF {float(kwargs.get('eps_scf', 1.0e-6)):g}",
            f"      MAX_SCF {int(kwargs.get('max_scf', 100))}",
            *scf_solver,
            "    &END SCF",
            "    &POISSON",
            f"      PERIODIC {kwargs.get('poisson_periodicity', 'NONE')}",
            f"      PSOLVER {kwargs.get('poisson_solver', 'MT')}",
            "    &END POISSON",
            "    &XC",
            "      &XC_FUNCTIONAL PBE",
            "      &END XC_FUNCTIONAL",
            "    &END XC",
            "  &END DFT",
            "  &SUBSYS",
            "    &CELL",
            "      ABC 20 20 20",
            f"      PERIODIC {kwargs.get('cell_periodicity', 'NONE')}",
            "    &END CELL",
            "    &TOPOLOGY",
            *(
                ["      &CENTER_COORDINATES T", "      &END CENTER_COORDINATES"]
                if kwargs.get("center_coordinates") else []
            ),
            "    &END TOPOLOGY",
            "    &COORD",
        ]
        for label, x, y, z in kwargs["atoms"]:
            lines.append(f"      {label} {x} {y} {z}")
        lines += ["    &END COORD"]
        for label, definition in kwargs["kind_definitions"].items():
            lines += [
                f"    &KIND {label}",
                f"      ELEMENT {definition.get('element', label)}",
                f"      BASIS_SET {definition.get('basis_set', 'DZVP-MOLOPT-SR-GTH')}",
                f"      POTENTIAL {definition.get('potential', 'GTH-PBE')}",
                "    &END KIND",
            ]
        lines += ["  &END SUBSYS", "&END FORCE_EVAL"]
        if str(kwargs.get("run_type", "GEO_OPT")).upper() == "GEO_OPT":
            lines += [
                "&MOTION", "  &GEO_OPT", "    OPTIMIZER BFGS",
                "  &END GEO_OPT", "&END MOTION",
            ]
        return "\n".join(lines) + "\n"


def _leaf_paths(value: Any, prefix: str):
    if isinstance(value, Mapping):
        if not value:
            yield prefix
        else:
            for key, child in value.items():
                yield from _leaf_paths(child, f"{prefix}.{key}")
    elif isinstance(value, list):
        if not value:
            yield prefix
        else:
            for index, child in enumerate(value):
                yield from _leaf_paths(child, f"{prefix}[{index}]")
    else:
        yield prefix


def _manifest(*, include_model_specifications: bool = True) -> dict[str, Any]:
    evidence = {
        "evidence_id": "EV-STRUCTURE-001",
        "source": {"paragraph": 12, "block_id": "paragraph-12", "text_sha256": "b" * 64},
        "block_kind": "paragraph",
        "text": "Synthetic explicit atom graph and coordinates for integration testing.",
    }
    field_sources = {
        field: {
            "evidence_ids": [evidence["evidence_id"]],
            "claim_ids": ["CL-STRUCTURE-001"],
            "source_locations": [{
                "evidence_id": evidence["evidence_id"],
                "paragraph": 12, "block_id": "paragraph-12",
            }],
        }
        for field in ("atoms", "bonds", "fragments", "expected", "donor_atoms")
    }
    spec = {
        "model_id": "surface-model-001",
        "atoms": [
            {"atom_id": "Cu-1", "element": "Cu", "position": [0.0, 0.0, 0.0]},
            {"atom_id": "O-1", "element": "O", "position": [2.0, 0.0, 0.0]},
        ],
        "bonds": [
            {
                "atom1": "Cu-1",
                "atom2": "O-1",
                "kind": "coordination",
                "distance_range_angstrom": [1.5, 2.5],
            }
        ],
        "fragments": {"oxygen-fragment": {"atom_ids": ["O-1"]}},
        "expected": {
            "atom_count": 2,
            "charge": 0,
            "multiplicity": 2,
            "candidate_count": 1,
            "formula": "CuO",
            "composition": {"Cu": 1, "O": 1},
        },
        "donor_atoms": ["O-1"],
        "build_constraints": {"center_coordinates": False},
        "field_provenance": field_sources,
    }
    for collection_name in ("atoms", "bonds"):
        for record_index, record in enumerate(spec[collection_name]):
            for leaf_path in _leaf_paths(record, f"{collection_name}[{record_index}]"):
                field_sources[leaf_path] = {
                    "evidence_ids": [evidence["evidence_id"]],
                    "claim_ids": ["CL-STRUCTURE-001"],
                    "source_locations": [{
                        "evidence_id": evidence["evidence_id"],
                        "paragraph": 12, "block_id": "paragraph-12",
                    }],
                }
    manifest = {
        "schema_version": "1.0.0",
        "project": {
            "project_id": "corr_dft_v4_1",
            "source_format": "docx",
            "project_adapter_id": "corr_dft_v4_1",
            "project_adapter": {"id": "corr_dft_v4_1", "version": "4.1.0", "api_version": "1.0.0"},
        },
        "systems": [],
        "models": [],
        "method": {},
        "tasks": [],
        "claims": [{
            "claim_id": "CL-STRUCTURE-001",
            "text": "Explicit structure fixture",
            "evidence_ids": [evidence["evidence_id"]],
        }],
        "evidence": [evidence],
        "confirmations": [{
            "evidence_ids": [evidence["evidence_id"]],
            "confirmed_by": "synthetic-owner",
            "rationale": "Synthetic fixture only.",
        }],
        "diagnostics": [],
        "unresolved_definitions": [],
        "compilation_status": "READY_FOR_APPROVAL",
        "source_document": {
            "file_name": "synthetic.docx",
            "size_bytes": 100,
            "sha256": "a" * 64,
            "parser": "synthetic-fixture",
        },
        "field_provenance": {},
        "profile_overlay": {
            "source_kind": "profile",
            "profile_source": "synthetic",
            "profile_version": "1.0.0",
            "values": {},
        },
        "profile_field_provenance": {},
        "profile_reconciliation": [],
        "unresolved_structured_fields": [],
    }
    if include_model_specifications:
        manifest["model_specifications"] = [spec]
    return manifest


def _profile() -> dict[str, Any]:
    return {"project_id": "corr_dft_v4_1", "schema_version": "1.0.0"}


def _plugin_config() -> dict[str, Any]:
    return {
        "plugin_id": PLUGIN_ID,
        "plugin_version": PLUGIN_VERSION,
        "parent_artifact_ids": ["SOURCE-001"],
        "format_ids": {
            "structure": "extxyz",
            "topology": "json_records",
            "metadata": "json_records",
            "validation_report": "json_records",
        },
        "pseudopotential_valence_by_model": {
            "surface-model-001": {"Cu": 11, "O": 6},
        },
        "transformation_config": {
            "config_id": "owner-approved-transforms-v1",
            "version": "1.0.0",
            "approved": True,
            "approved_by": "synthetic-owner",
            "candidate_transforms_by_model": {
                "surface-model-001": [{
                    "candidate_id": "candidate-001",
                    "fragment_id": "oxygen-fragment",
                    "origin": [0.0, 0.0, 0.0],
                    "axis": [0.0, 0.0, 1.0],
                    "angle_degrees": 15.0,
                    "translation": [0.0, 0.0, 0.0],
                }],
            },
            "random_seed_by_model": {"surface-model-001": 17},
            "donor_atoms_by_model": {"surface-model-001": ["O-1"]},
        },
    }


def _synthetic_dft_profile_metadata(asset_root: Path) -> dict[str, Any]:
    """Complete source-linked fixture for local CP2K input contract tests only."""
    asset_root.mkdir(parents=True, exist_ok=True)
    basis_path = asset_root / "SYNTHETIC_TEST_BASIS_MOLOPT"
    potential_path = asset_root / "SYNTHETIC_TEST_GTH_POTENTIALS"
    basis_path.write_bytes(b"SYNTHETIC_TEST BASIS bytes; not a CP2K calculation input\\n")
    potential_path.write_bytes(b"SYNTHETIC_TEST POTENTIAL bytes; not a CP2K calculation input\\n")
    basis_sha = hashlib.sha256(basis_path.read_bytes()).hexdigest()
    potential_sha = hashlib.sha256(potential_path.read_bytes()).hexdigest()
    evidence_ids = {
        "basis": "SYNTHETIC_TEST-EV-BASIS",
        "potential": "SYNTHETIC_TEST-EV-POTENTIAL",
        "compatibility": "SYNTHETIC_TEST-EV-BASIS-POTENTIAL-COMPATIBILITY",
        "runtime": "SYNTHETIC_TEST-EV-CP2K-RUNTIME",
        "convergence": "SYNTHETIC_TEST-EV-CONVERGENCE",
    }
    return {
        "status": "VALIDATED_FOR_SCOPE",
        "source_evidence_ids": list(evidence_ids.values()),
        "basis_potential_compatibility": "VERIFIED",
        "basis_potential_compatibility_evidence_id": evidence_ids["compatibility"],
        "basis_potential_compatibility_evidence_sha256": "a" * 64,
        "basis_potential_file_paths": {
            "basis": str(basis_path),
            "potential": str(potential_path),
        },
        "basis_potential_file_sha256": {
            "basis": basis_sha,
            "potential": potential_sha,
        },
        "basis_potential_file_evidence_ids": {
            "basis": evidence_ids["basis"],
            "potential": evidence_ids["potential"],
        },
        "runtime_validation_status": "PASS",
        "runtime_evidence_id": evidence_ids["runtime"],
        "runtime_evidence_sha256": "b" * 64,
        "runtime_cp2k_version": "SYNTHETIC_TEST_NO_EXECUTION",
        "supported_cp2k_versions": ["SYNTHETIC_TEST_NO_EXECUTION"],
        "convergence_status": {
            "status": "PASS",
            "evidence_id": evidence_ids["convergence"],
            "report_sha256": "c" * 64,
        },
    }


def _plan(
    structure_path: Path, *, operation: str = "cp2k.geo_opt",
) -> dict[str, Any]:
    dft_profile = _synthetic_dft_profile_metadata(structure_path.parent / "SYNTHETIC_TEST_DFT_assets")
    return {
        "schema_version": "1.0",
        "plan_id": "synthetic-cp2k-plan",
        "title": "Synthetic CP2K input preparation",
        "scientific_question": "Verify the approved structure-to-input handoff.",
        "project_root": str(structure_path.parent),
        "structure": {
            "path": str(structure_path),
            "format": "extxyz",
            "cell": {"a": 20.0, "b": 20.0, "c": 20.0, "alpha": 90.0, "beta": 90.0, "gamma": 90.0},
        },
        "method": {
            "xc": "PBE",
            "basis_set": "DZVP-MOLOPT-SR-GTH",
            "pseudopotential": "GTH-PBE",
            "cutoff_ry": 500,
            "rel_cutoff_ry": 60,
            "scf": {"method": "OT", "eps_scf": 1.0e-6, "max_scf": 100},
            "charge": 0,
            "multiplicity": 2,
            "kind_definitions": {
                "Cu": {
                    "element": "Cu",
                    "basis_set": "DZVP-MOLOPT-SR-GTH",
                    "potential": "GTH-PBE",
                    "valence_electrons": 11,
                },
                "O": {
                    "element": "O",
                    "basis_set": "DZVP-MOLOPT-SR-GTH",
                    "potential": "GTH-PBE",
                    "valence_electrons": 6,
                },
            },
            "basis_file_name": "BASIS_MOLOPT",
            "potential_file_name": "GTH_POTENTIALS",
            "poisson_solver": "MT",
            "cell_periodicity": "NONE",
            "poisson_periodicity": "NONE",
            "uks": True,
            "center_coordinates": True,
            "optimization": (
                {
                    "max_opt_steps": 200,
                    "max_force_hartree_per_bohr": 4.5e-4,
                } if operation == "cp2k.geo_opt" else {}
            ),
        },
        "calculations": [{
            "id": "vibrations" if operation == "cp2k.vibrational_analysis" else "relax",
            "operation": operation,
            "tool_version": "2025.1",
            "output_files": (
                {"cp2k_output": "cp2k.out", "vibrational_analysis": "vibrations.vibLog"}
                if operation == "cp2k.vibrational_analysis"
                else {"cp2k_output": "cp2k.out", "optimized_structure": "optimized.xyz"}
            ),
            **({
                "vibrational_analysis": {
                    "dx_angstrom": 0.01,
                    "thermochemistry": True,
                    "temperature_k": 298.15,
                    "pressure_pa": 101325.0,
                },
                "outputs": ["cp2k_output", "vibrational_analysis"],
            } if operation == "cp2k.vibrational_analysis" else {}),
        }],
        "execution": {"backend": "ucas", "resources": {"profile": "synthetic-cpu"}},
        "analysis": {"operation": "dft.artifact.read", "reader_id": "cp2k-output-tools"},
        "quality_gates": (
            {"geo_opt_converged": {"source": "synthetic"}}
            if operation == "cp2k.geo_opt" else {}
        ),
        "retry_policy": {"infrastructure_retries": 0, "scientific_parameter_changes": False},
        "metadata": {
            "synthetic_fixture_only": True,
            "dft_configuration_profile": dft_profile,
        },
    }


def _prepare_pipeline(tmp_path: Path, manifest: Mapping[str, Any] | None = None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    active_manifest = dict(manifest or _manifest())
    run_id = pipeline.lifecycle.create("corr_dft_v4_1", active_manifest)
    run_root = pipeline._run_root(run_id)
    run_root.mkdir(parents=True)
    (run_root / "manifest.json").write_text(
        json.dumps(active_manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    pipeline.lifecycle.transition(run_id, "DOCX_INGEST", "COMPLETED", outputs={})
    pipeline.lifecycle.transition(run_id, "PLAN_COMPILE", "COMPLETED", outputs={})
    pipeline.lifecycle.transition(run_id, "EVIDENCE_REVIEW", "COMPLETED", outputs={})
    return pipeline, run_id, run_root


def _preview_renderer(_candidate: Mapping[str, Any], path: Path) -> None:
    path.write_bytes(b"synthetic-preview-image")


def _candidate_validator(structure_path, topology_path, expected, *, pseudopotential_valence):
    return {
        "status": "PASS",
        "structure_sha256": hashlib.sha256(Path(structure_path).read_bytes()).hexdigest(),
        "atom_count": 2,
        "formula": "CuO",
        "composition": {"Cu": 1, "O": 1},
        "charge": 0,
        "multiplicity": 2,
        "pseudopotential_electron_count": 17,
    }


def _generate_approved_model(tmp_path: Path):
    pipeline, run_id, run_root = _prepare_pipeline(tmp_path)
    artifact_root = tmp_path / "data-analysis-project"
    artifact_root.mkdir()
    api = FakeDataAnalysisAPI()
    api.add_source(artifact_root)
    generated = pipeline.generate_models(
        run_id,
        {"plugin_config": _plugin_config()},
        data_analysis_api=api,
        preview_renderer=None,
        validator=_candidate_validator,
        project_profile=_profile(),
        data_analysis_project_root=artifact_root,
    )
    assert generated["pipeline_result"]["status"] == "AWAITING_APPROVAL"
    candidate = generated["pipeline_result"]["candidate_results"][0]
    approval = pipeline.approve_model(
        run_id,
        candidate_id=candidate["candidate_id"],
        approver="synthetic-owner",
        approved=True,
    )
    return pipeline, run_id, run_root, artifact_root, api, candidate, approval


def test_manifest_model_specs_generate_real_ase_structure_and_preserve_field_provenance(tmp_path: Path):
    pipeline, run_id, run_root = _prepare_pipeline(tmp_path)
    artifact_root = tmp_path / "data-analysis-project"
    artifact_root.mkdir()
    api = FakeDataAnalysisAPI()
    api.add_source(artifact_root)

    result = pipeline.generate_models(
        run_id,
        {"plugin_config": _plugin_config()},
        data_analysis_api=api,
        preview_renderer=None,
        # validator=None selects the production validate_candidate implementation.
        project_profile=_profile(),
        data_analysis_project_root=artifact_root,
    )

    assert result["pipeline_result"]["status"] == "AWAITING_APPROVAL"
    candidate = result["pipeline_result"]["candidate_results"][0]
    structure = Path(candidate["structure_path"])
    topology = Path(candidate["topology_path"])
    metadata = Path(candidate["metadata_path"])
    assert structure.is_file() and structure.stat().st_size > 0
    from ase.io import read as ase_read
    persisted_atoms = ase_read(str(structure), index=0)
    assert persisted_atoms.get_chemical_symbols() == ["Cu", "O"]
    assert persisted_atoms.arrays["atom_id"].tolist() == ["Cu-1", "O-1"]
    expected_positions = [
        [0.0, 0.0, 0.0],
        [2.0 * math.cos(math.radians(15.0)), 2.0 * math.sin(math.radians(15.0)), 0.0],
    ]
    for actual, expected in zip(persisted_atoms.get_positions().tolist(), expected_positions):
        assert actual == pytest.approx(expected, abs=1e-8)
    assert topology.is_file() and metadata.is_file()
    topology_record = json.loads(topology.read_text(encoding="utf-8"))
    assert [atom["atom_id"] for atom in topology_record["atoms"]] == ["Cu-1", "O-1"]
    assert [atom["element"] for atom in topology_record["atoms"]] == ["Cu", "O"]
    for atom, expected in zip(topology_record["atoms"], expected_positions):
        assert atom["position"] == pytest.approx(expected, abs=1e-8)
    assert topology_record["bonds"] == [{
        "atom1": "Cu-1", "atom2": "O-1", "kind": "coordination",
        "distance_range_angstrom": [1.5, 2.5],
    }]
    assert topology_record["fragments"] == {"oxygen-fragment": {"atom_ids": ["O-1"]}}
    assert candidate["validation_report"]["status"] == "PASS"
    assert candidate["validation_report"]["diagnostics"] == []
    assert candidate["validation_report"]["bond_count"] == 1
    assert (run_root / "model_candidates").is_dir()
    assert candidate["artifact"]["source_system"] == "Data_analysis"
    assert candidate["artifact"]["verified"] is True
    artifact_record = api.records[(str(artifact_root.resolve()), candidate["artifact"]["artifact_id"])]
    assert artifact_record["parent_artifact_ids"] == ["SOURCE-001"]

    stored_metadata = json.loads(metadata.read_text(encoding="utf-8"))
    lineages = stored_metadata["source_evidence"]
    review_package = json.loads(Path(result["pipeline_result"]["review_package"]).read_text(encoding="utf-8"))
    assert review_package["review_status"] == "AWAITING_USER_REVIEW"
    preview_path = Path(result["pipeline_result"]["review_package"]).parent / review_package["candidates"][0]["preview"]
    assert preview_path.is_file() and preview_path.read_bytes().startswith(bytes([137, 80, 78, 71]))
    for field in ("atoms", "bonds", "fragments", "expected", "donor_atoms", "candidate_transforms", "random_seed"):
        entry = next(item for item in lineages if item["field_path"].endswith("." + field))
        if field in {"atoms", "bonds", "fragments", "expected", "donor_atoms"}:
            assert "EV-STRUCTURE-001" in entry["evidence_ids"]
            assert entry["source_document_sha256"] == "a" * 64
            assert entry["manifest_sha256"]
            assert entry["source_locations"]
        else:
            assert len(entry["config_sha256"]) == 64
            assert entry["config_id"] == "owner-approved-transforms-v1"
        assert entry["profile_version"] == "1.0.0"
        assert entry["profile_sha256"]
    leaf_paths = [
        path
        for collection_name in ("atoms", "bonds")
        for record_index, record in enumerate(_manifest()["model_specifications"][0][collection_name])
        for path in _leaf_paths(record, f"{collection_name}[{record_index}]")
    ]
    for leaf_path in leaf_paths:
        entry = next(item for item in lineages if item["field_path"].endswith("." + leaf_path))
        assert entry["evidence_ids"] == ["EV-STRUCTURE-001"]
        assert entry["claim_ids"] == ["CL-STRUCTURE-001"]
        assert entry["source_locations"][0]["evidence_id"] == "EV-STRUCTURE-001"
    assert all("EV-STRUCTURE-001" in item.get("evidence_ids", []) for item in lineages if item["source_kind"] == "confirmed_manifest_evidence")
    pipeline.close()


def test_missing_topology_or_unconfirmed_coordinates_blocks_before_output_or_artifact_side_effects(tmp_path: Path):
    manifest = _manifest()
    manifest["model_specifications"][0]["bonds"] = []
    pipeline, run_id, run_root = _prepare_pipeline(tmp_path, manifest)
    artifact_root = tmp_path / "data-analysis-project"
    artifact_root.mkdir()
    api = FakeDataAnalysisAPI()
    api.add_source(artifact_root)
    result = pipeline.generate_models(
        run_id, {"plugin_config": _plugin_config()},
        data_analysis_api=api, preview_renderer=_preview_renderer,
        validator=_candidate_validator, project_profile=_profile(),
        data_analysis_project_root=artifact_root,
    )
    assert result["status"] == "BLOCKED"
    assert any(item["field"].endswith(".bonds") for item in result["blocking_diagnostics"])
    assert not (run_root / "model_candidates").exists()
    assert not api.calls
    assert pipeline.lifecycle.stage(run_id, "MODEL_GENERATE")["status"] == "BLOCKED"
    pipeline.close()


@pytest.mark.parametrize("mutation", [
    "empty_claim_ids", "unknown_claim_id", "unrelated_claim_id",
    "malformed_locator", "mismatched_locator",
])
def test_field_lineage_rejects_missing_or_unrelated_claims_and_invalid_locators(mutation: str):
    manifest = _manifest()
    source = manifest["model_specifications"][0]["field_provenance"]["atoms[0].element"]
    if mutation == "empty_claim_ids":
        source["claim_ids"] = []
    elif mutation == "unknown_claim_id":
        source["claim_ids"] = ["CL-DOES-NOT-EXIST"]
    elif mutation == "unrelated_claim_id":
        manifest["claims"].append({
            "claim_id": "CL-OTHER", "evidence_ids": ["EV-OTHER"], "text": "Unrelated claim"
        })
        source["claim_ids"] = ["CL-OTHER"]
    elif mutation == "malformed_locator":
        source["source_locations"] = [{}]
    elif mutation == "mismatched_locator":
        source["source_locations"] = [{
            "evidence_id": "EV-STRUCTURE-001", "paragraph": 99, "block_id": "paragraph-99"
        }]
    result = compile_project_model_specs(
        manifest, _profile(), _plugin_config(),
        manifest_sha256="c" * 64, profile_origin="synthetic-profile.json",
        profile_sha256="d" * 64,
    )
    assert result.status == "BLOCKED"
    assert any(item["field"] == "models[0].atoms[0].element" for item in result.blockers)


@pytest.mark.parametrize("model_id", ["../escape", "/tmp/outside", r"C:\\outside", ".", ".."])
def test_model_id_must_be_a_safe_single_path_component(model_id: str):
    manifest = _manifest()
    manifest["model_specifications"][0]["model_id"] = model_id
    result = compile_project_model_specs(
        manifest, _profile(), _plugin_config(),
        manifest_sha256="c" * 64, profile_origin="synthetic-profile.json",
        profile_sha256="d" * 64,
    )
    assert result.status == "BLOCKED"
    assert any(item["field"] == "models[0].model_id" for item in result.blockers)


@pytest.mark.parametrize("expected_field", ["formula", "composition"])
def test_expected_formula_and_composition_cannot_be_omitted(expected_field: str):
    manifest = _manifest()
    manifest["model_specifications"][0]["expected"].pop(expected_field)
    result = compile_project_model_specs(
        manifest, _profile(), _plugin_config(),
        manifest_sha256="c" * 64, profile_origin="synthetic-profile.json",
        profile_sha256="d" * 64,
    )
    assert result.status == "BLOCKED"
    assert result.model_specs == ()


def test_unsafe_candidate_id_blocks_before_candidate_output_or_artifact_side_effects(tmp_path: Path):
    config = _plugin_config()
    config["transformation_config"]["candidate_transforms_by_model"]["surface-model-001"][0]["candidate_id"] = "../escape"
    pipeline, run_id, run_root = _prepare_pipeline(tmp_path)
    artifact_root = tmp_path / "data-analysis-project"
    artifact_root.mkdir()
    api = FakeDataAnalysisAPI()
    api.add_source(artifact_root)
    result = pipeline.generate_models(
        run_id, {"plugin_config": config},
        data_analysis_api=api, preview_renderer=_preview_renderer,
        validator=_candidate_validator, project_profile=_profile(),
        data_analysis_project_root=artifact_root,
    )
    assert result["status"] == "BLOCKED"
    assert not (run_root / "model_candidates").exists()
    assert not api.calls
    pipeline.close()


def test_cli_exit_code_reads_nested_pipeline_blocked_and_fail_statuses():
    assert _project_result_exit_code({"pipeline_result": {"status": "BLOCKED"}}) == 2
    assert _project_result_exit_code({"pipeline_result": {"status": "FAIL"}}) == 1
    assert _project_result_exit_code({"status": "AWAITING_APPROVAL",
                                      "pipeline_result": {"status": "AWAITING_APPROVAL"}}) == 0


@pytest.mark.parametrize("mutation,expected_code", [
    ("duplicate_atom_id", "NEEDS_MODEL_SPECIFICATION"),
    ("invalid_coordinate", "NEEDS_MODEL_SPECIFICATION"),
    ("unknown_bond_atom", "NEEDS_MODEL_SPECIFICATION"),
    ("unconfirmed_evidence", "GENUINE_SCIENTIFIC_DECISION"),
    ("missing_transform", "GENUINE_SCIENTIFIC_DECISION"),
])
def test_model_spec_compiler_returns_typed_blockers_for_ambiguous_or_unconfirmed_inputs(
    mutation: str, expected_code: str,
):
    manifest = _manifest()
    config = _plugin_config()
    spec = manifest["model_specifications"][0]
    if mutation == "duplicate_atom_id":
        spec["atoms"][1]["atom_id"] = spec["atoms"][0]["atom_id"]
    elif mutation == "invalid_coordinate":
        spec["atoms"][0]["position"] = [float("nan"), 0.0, 0.0]
    elif mutation == "unknown_bond_atom":
        spec["bonds"][0]["atom2"] = "UNKNOWN"
    elif mutation == "unconfirmed_evidence":
        manifest["confirmations"] = []
    elif mutation == "missing_transform":
        config["transformation_config"]["candidate_transforms_by_model"] = {}
    result = compile_project_model_specs(
        manifest, _profile(), config,
        manifest_sha256="c" * 64,
        profile_origin="synthetic-profile.json",
        profile_sha256="d" * 64,
    )
    assert result.status == "BLOCKED"
    assert result.model_specs == ()
    assert any(item["code"] == expected_code for item in result.blockers)


def test_freeze_approved_structure_and_prepare_resolver_verified_cp2k_input_without_workflow_run(tmp_path: Path):
    pipeline, run_id, run_root, artifact_root, api, candidate, approval = _generate_approved_model(tmp_path)
    plan = _plan(Path(candidate["structure_path"]))
    frozen = pipeline.freeze_calculation_plan(run_id, plan)
    assert frozen["status"] == "FROZEN"
    assert frozen["workflow_run_created"] is False

    FakeCP2KInputBuilder.instances.clear()
    original_approved_inputs = pipeline._approved_model_inputs

    def target_bound_approved_inputs(*args, **kwargs):
        approved, selected_candidate, structure_path, selected_root = original_approved_inputs(*args, **kwargs)
        return approved, {**selected_candidate, "target_id": "target-h2"}, structure_path, selected_root

    pipeline._approved_model_inputs = target_bound_approved_inputs

    def linter(input_path: str, base_dir: str | None = None):
        path = Path(input_path)
        return {"status": "passed", "bytes": path.stat().st_size, "validator": "synthetic-linter"}

    prepared = pipeline.prepare_cp2k_inputs(
        run_id,
        data_analysis_api=api,
        chem_scitoolkit={
            "status": "AVAILABLE",
            "api_repository": "Tuzhidingdong/chem-scitoolkit",
            "api_commit": CHEM_SCI_TOOLKIT_COMMIT,
            "library_version": "synthetic-adapter-test",
            "builder_class": FakeCP2KInputBuilder,
            "validator": linter,
        },
        data_analysis_project_root=artifact_root,
        input_generation_tier="Balanced",
    )
    if prepared["status"] != "PREPARED_AND_REGISTERED":
        receipt = prepared.get("cp2k_advisor_receipt") or {}
        audit_after = receipt.get("audit_after") or {}
        diagnostics = audit_after.get("diagnostics") or []
        revision_advice = audit_after.get("revision_advice") or []
        raise AssertionError(
            "CP2K Advisor blocked manifest input: "
            f"status={prepared['status']} advisor_status={receipt.get('status')} "
            f"audit_after_status={audit_after.get('status')} "
            f"diagnostics={[(item.get('code'), item.get('severity'), item.get('message')) for item in diagnostics]} "
            f"revision_fields={[(item.get('field'), item.get('target_value')) for item in revision_advice]} "
            f"owner_options={receipt.get('owner_options')}"
        )
    input_path = Path(prepared["input_path"])
    assert input_path.is_file() and input_path.suffix == ".inp"
    assert hashlib.sha256(input_path.read_bytes()).hexdigest() == prepared["input_sha256"]
    assert Path(prepared["resolved_path"]).read_bytes() == input_path.read_bytes()
    assert prepared["approved_structure_artifact_id"] == approval["artifact_id"]
    assert prepared["cp2k_advisor_receipt"]["status"] == "PASS_AFTER_REWRITE"
    prepared_deck = input_path.read_text(encoding="utf-8")
    assert "&DIAGONALIZATION" in prepared_deck
    assert "&SMEAR ON" in prepared_deck
    assert "ADDED_MOS 100" in prepared_deck
    assert prepared["target_id"] == "target-h2"
    assert prepared["input_generation"]["system"]["target_id"] == "target-h2"
    assert prepared["input_parent_artifact_ids"] == [approval["artifact_id"]]
    input_record = api.records[(str(artifact_root.resolve()), prepared["input_artifact_id"])]
    assert input_record["parent_artifact_ids"] == [approval["artifact_id"]]
    assert input_record["provenance"]["target_id"] == "target-h2"
    prepared_events = [
        json.loads(event["payload_json"])
        for event in pipeline.store.events(run_id)
        if event.get("event") == "CP2K_INPUTS_PREPARED"
    ]
    assert prepared_events[-1]["target_id"] == "target-h2"
    builder = FakeCP2KInputBuilder.instances[-1]
    assert builder.build_parameters["basis_file_name"] == "BASIS_MOLOPT"
    assert builder.build_parameters["potential_file_name"] == "GTH_POTENTIALS"
    assert builder.build_parameters["run_type"] == "GEO_OPT"
    assert pipeline.lifecycle.stage(run_id, "WORKFLOW_EXECUTION")["status"] == "PENDING"
    assert pipeline.store._db.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0] == 0
    pipeline.close()


def test_cp2k_input_preparation_blocks_unapproved_or_modified_structure_and_bad_linter_without_registering_deck(tmp_path: Path):
    pipeline, run_id, run_root, artifact_root, api, candidate, approval = _generate_approved_model(tmp_path)
    chem = {
        "status": "AVAILABLE", "api_commit": CHEM_SCI_TOOLKIT_COMMIT,
        "library_version": "synthetic-adapter-test",
        "builder_class": FakeCP2KInputBuilder,
        "validator": lambda **kwargs: {"status": "passed"},
    }
    with pytest.raises(RuntimeError, match="CalculationPlan"):
        pipeline.prepare_cp2k_inputs(run_id, data_analysis_api=api, chem_scitoolkit=chem,
                                     data_analysis_project_root=artifact_root)
    bad_plan = _plan(Path(candidate["structure_path"]))
    bad_plan["method"].pop("basis_file_name")
    with pytest.raises(Exception):
        pipeline.freeze_calculation_plan(run_id, bad_plan)
    pipeline.close()

    # A fresh run proves the approval SHA is rechecked immediately before input preparation.
    pipeline, run_id, run_root, artifact_root, api, candidate, approval = _generate_approved_model(tmp_path / "tamper")
    plan = _plan(Path(candidate["structure_path"]))
    pipeline.freeze_calculation_plan(run_id, plan)
    Path(candidate["structure_path"]).write_text("tampered structure bytes", encoding="utf-8")
    with pytest.raises(ValueError, match="approved structure bytes"):
        pipeline.prepare_cp2k_inputs(
            run_id, data_analysis_api=api, chem_scitoolkit=chem,
            data_analysis_project_root=artifact_root, input_generation_tier="Balanced",
        )
    assert not (run_root / "derived" / "cp2k_inputs").exists()
    pipeline.close()

    pipeline, run_id, run_root, artifact_root, api, candidate, approval = _generate_approved_model(tmp_path / "linter")
    pipeline.freeze_calculation_plan(run_id, _plan(Path(candidate["structure_path"])))
    previous_calls = len(api.calls)
    def failed_linter(**kwargs):
        return {"status": "failed", "returncode": 1, "stderr": "synthetic parse rejection"}
    failed_chem = {**chem, "validator": failed_linter}
    with pytest.raises(ValueError, match="parser-linter did not pass"):
        pipeline.prepare_cp2k_inputs(
            run_id, data_analysis_api=api, chem_scitoolkit=failed_chem,
            data_analysis_project_root=artifact_root, input_generation_tier="Balanced",
        )
    assert len(api.calls) == previous_calls
    assert not (run_root / "derived" / "cp2k_inputs" / "relax.inp").exists()
    pipeline.close()


def test_prepare_cp2k_inputs_requires_explicit_approval_and_complete_kind_references(tmp_path: Path):
    pipeline, run_id, run_root = _prepare_pipeline(tmp_path)
    artifact_root = tmp_path / "data-analysis-project"
    artifact_root.mkdir()
    api = FakeDataAnalysisAPI()
    api.add_source(artifact_root)
    generated = pipeline.generate_models(
        run_id,
        {"plugin_config": _plugin_config()},
        data_analysis_api=api,
        preview_renderer=_preview_renderer,
        validator=_candidate_validator,
        project_profile=_profile(),
        data_analysis_project_root=artifact_root,
    )
    assert generated["pipeline_result"]["status"] == "AWAITING_APPROVAL"
    chem = {
        "status": "AVAILABLE",
        "api_commit": CHEM_SCI_TOOLKIT_COMMIT,
        "library_version": "synthetic-adapter-test",
        "builder_class": FakeCP2KInputBuilder,
        "validator": lambda **kwargs: {"status": "passed"},
    }
    with pytest.raises(RuntimeError, match="explicit model approval"):
        pipeline.prepare_cp2k_inputs(
            run_id, data_analysis_api=api, chem_scitoolkit=chem,
            data_analysis_project_root=artifact_root,
        )
    assert not (run_root / "derived" / "cp2k_inputs").exists()

    candidate = generated["pipeline_result"]["candidate_results"][0]
    pipeline.approve_model(
        run_id, candidate_id=candidate["candidate_id"],
        approver="synthetic-owner", approved=True,
    )
    incomplete = _plan(Path(candidate["structure_path"]))
    incomplete["method"]["kind_definitions"]["Cu"].pop("basis_set")
    with pytest.raises(Exception):
        pipeline.freeze_calculation_plan(run_id, incomplete)
    assert pipeline.lifecycle.stage(run_id, "CALCULATION_PLAN")["status"] == "PENDING"
    pipeline.close()


def test_freeze_and_input_preparation_reject_modified_plan_and_data_analysis_structure_bytes(tmp_path: Path):
    pipeline, run_id, run_root, artifact_root, api, candidate, approval = _generate_approved_model(tmp_path)
    plan = _plan(Path(candidate["structure_path"]))
    frozen = pipeline.freeze_calculation_plan(run_id, plan)
    plan_path = Path(frozen["plan_path"])

    # The on-disk plan is immutable after lifecycle freeze.
    plan_path.write_text(json.dumps({**plan, "title": "tampered after freeze"}), encoding="utf-8")
    with pytest.raises(ValueError, match="CalculationPlan file SHA-256"):
        pipeline.prepare_cp2k_inputs(
            run_id,
            data_analysis_api=api,
            chem_scitoolkit={
                "status": "AVAILABLE",
                "api_commit": CHEM_SCI_TOOLKIT_COMMIT,
                "library_version": "synthetic-adapter-test",
                "builder_class": FakeCP2KInputBuilder,
                "validator": lambda **kwargs: {"status": "passed"},
            },
            data_analysis_project_root=artifact_root,
            input_generation_tier="Balanced",
        )
    assert not (run_root / "derived" / "cp2k_inputs").exists()
    pipeline.close()

    pipeline, run_id, run_root, artifact_root, api, candidate, approval = _generate_approved_model(tmp_path / "artifact-tamper")
    frozen = pipeline.freeze_calculation_plan(run_id, _plan(Path(candidate["structure_path"])))
    stored_structure = api.files[(str(artifact_root.resolve()), approval["artifact_id"])]
    stored_structure.write_text("tampered registered Artifact bytes", encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        pipeline.prepare_cp2k_inputs(
            run_id,
            data_analysis_api=api,
            chem_scitoolkit={
                "status": "AVAILABLE",
                "api_commit": CHEM_SCI_TOOLKIT_COMMIT,
                "library_version": "synthetic-adapter-test",
                "builder_class": FakeCP2KInputBuilder,
                "validator": lambda **kwargs: {"status": "passed"},
            },
            data_analysis_project_root=artifact_root,
            input_generation_tier="Balanced",
        )
    assert not (run_root / "derived" / "cp2k_inputs").exists()
    assert pipeline.lifecycle.stage(run_id, "WORKFLOW_EXECUTION")["status"] == "PENDING"
    assert pipeline.store._db.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0] == 0
    pipeline.close()


def test_vibrational_analysis_plan_tiers_preparation_and_prepared_execution_handoff(
    tmp_path: Path, monkeypatch,
):
    from pipeline_contracts import runtime_config, real_workflow

    pipeline, run_id, _run_root, artifact_root, api, candidate, approval = _generate_approved_model(tmp_path)
    plan = _plan(
        Path(candidate["structure_path"]),
        operation="cp2k.vibrational_analysis",
    )
    plan["project_root"] = str(artifact_root)
    frozen = pipeline.freeze_calculation_plan(run_id, plan)
    assert frozen["status"] == "FROZEN"
    assert frozen["workflow_run_created"] is False

    tier_options = pipeline.input_generation_tier_options(
        run_id,
        data_analysis_api=api,
        data_analysis_project_root=artifact_root,
        resources={"mpi_ranks": 16, "total_mem_gb": 16, "cpus_per_task": 1},
    )
    assert tier_options["tiers"]["Balanced"]["parameters"]["operation"] == (
        "cp2k.vibrational_analysis"
    )
    assert not any(
        "几何优化" in item
        for item in tier_options["tiers"]["Balanced"]["unresolved_fields"]
    )

    original_approved_inputs = pipeline._approved_model_inputs

    def target_bound_approved_inputs(*args, **kwargs):
        approved, selected_candidate, structure_path, selected_root = original_approved_inputs(*args, **kwargs)
        return approved, {**selected_candidate, "target_id": "target-vib"}, structure_path, selected_root

    pipeline._approved_model_inputs = target_bound_approved_inputs

    def linter(input_path: str, base_dir: str | None = None):
        path = Path(input_path)
        deck = path.read_text(encoding="utf-8")
        assert "&VIBRATIONAL_ANALYSIS" in deck
        assert "DX [angstrom] 0.01" in deck
        assert "DX 0.01 [angstrom]" not in deck
        assert any(line.strip() in {"THERMOCHEMISTRY", "THERMOCHEMISTRY .TRUE.", "THERMOCHEMISTRY TRUE"} for line in deck.splitlines())
        assert "TC_TEMPERATURE [K] 298.15" in deck
        assert "TC_PRESSURE [Pa] 101325" in deck
        assert "&PROGRAM_RUN_INFO ON" in deck
        assert "FILENAME =vibrations.vibLog" in deck
        assert "&CENTER_COORDINATES" in deck
        assert "&MOTION" not in deck
        assert "&GEO_OPT" not in deck
        return {"status": "passed", "bytes": path.stat().st_size, "validator": "synthetic-linter"}

    prepared = pipeline.prepare_cp2k_inputs(
        run_id,
        data_analysis_api=api,
        chem_scitoolkit={
            "status": "AVAILABLE",
            "api_repository": "Tuzhidingdong/chem-scitoolkit",
            "api_commit": CHEM_SCI_TOOLKIT_COMMIT,
            "library_version": "synthetic-adapter-test",
            "builder_class": FakeCP2KInputBuilder,
            "validator": linter,
        },
        data_analysis_project_root=artifact_root,
        input_generation_tier="Balanced",
        resources={"mpi_ranks": 16, "total_mem_gb": 16, "cpus_per_task": 1},
    )
    assert prepared["status"] == "PREPARED_AND_REGISTERED", prepared.get("diagnostics")
    assert prepared["approved_structure_artifact_id"] == approval["artifact_id"]
    assert prepared["cp2k_advisor_receipt"]["status"] in {"PASS", "PASS_AFTER_REWRITE"}
    deck = Path(prepared["input_path"]).read_text(encoding="utf-8")
    assert "&VIBRATIONAL_ANALYSIS" in deck
    assert "&CENTER_COORDINATES" in deck
    assert "&MOTION" not in deck
    assert "&GEO_OPT" not in deck
    builder = FakeCP2KInputBuilder.instances[-1]
    assert builder.constructor_parameters["run_type"] == "ENERGY"
    assert builder.build_parameters["run_type"] == "ENERGY"
    assert "RUN_TYPE VIBRATIONAL_ANALYSIS" in deck
    assert builder.build_parameters["center_coordinates"] is True
    assert prepared["input_parent_artifact_ids"] == [approval["artifact_id"]]

    runtime_cfg = tmp_path / "runtime.json"
    runtime_cfg.write_text("{}", encoding="utf-8")
    dft_profile = plan["metadata"]["dft_configuration_profile"]
    source_runtime_files = dft_profile["basis_potential_file_paths"]
    basis_runtime_path = tmp_path / str(plan["method"]["basis_file_name"])
    potential_runtime_path = tmp_path / str(plan["method"]["potential_file_name"])
    basis_runtime_path.write_bytes(Path(source_runtime_files["basis"]).read_bytes())
    potential_runtime_path.write_bytes(Path(source_runtime_files["potential"]).read_bytes())
    runtime_files = {
        "basis": str(basis_runtime_path),
        "potential": str(potential_runtime_path),
    }
    monkeypatch.setattr(
        runtime_config, "load_runtime_config",
        lambda _path: {"input_files": dict(runtime_files)},
    )
    monkeypatch.setattr(
        runtime_config, "validate_runtime_for_backend",
        lambda _runtime, _backend_id, _profile: (
            {"backend_id": "ucas"},
            {"nodes": 1, "ntasks": 16, "cpus_per_task": 1},
        ),
    )
    captured = {}

    class _PreparedAdapter:
        def preflight_prepared(self, task, handoff, *, hpc_preflight):
            captured["task"] = dict(task)
            captured["handoff"] = dict(handoff)
            captured["hpc_preflight"] = hpc_preflight
            return {"ready": True, "status": "READY"}

    adapter = _PreparedAdapter()
    monkeypatch.setattr(
        real_workflow, "build_real_workflow_adapter",
        lambda *_args, **_kwargs: adapter,
    )
    result = pipeline.execute_prepared_cp2k_inputs(
        run_id,
        data_analysis_api=api,
        data_analysis_project_root=artifact_root,
        runtime_config=runtime_cfg,
        authorize_submission=False,
    )
    assert result["status"] == "PREFLIGHT_READY"
    assert captured["hpc_preflight"] is True
    task = captured["task"]
    handoff = captured["handoff"]
    assert task["operation"] == "cp2k.vibrational_analysis"
    assert task["task_id"].startswith("vib-")
    assert handoff["plan_sha256"] == frozen["plan_sha256"]
    assert handoff["structure_artifact_id"] == approval["artifact_id"]
    assert handoff["backend_package"]["calculation_operation"] == (
        "cp2k.vibrational_analysis"
    )
    assert "vibrational_analysis" in handoff["backend_package"]["requested_outputs"]
    assert "optimized_structure" not in handoff["backend_package"]["requested_outputs"]
    assert handoff["resource_overrides"]["ntasks"] > 0
    assert handoff["resource_overrides"]["memory"]
    assert handoff["resource_overrides"]["cpus_per_task"] == 1
    assert pipeline.lifecycle.stage(run_id, "WORKFLOW_EXECUTION")["status"] == "PENDING"
    assert pipeline.store._db.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0] == 0
    pipeline.close()


def test_undeclared_cp2k_operation_remains_fail_closed(tmp_path: Path):
    payload = _plan(tmp_path / "unmaterialized-structure.extxyz")
    payload["calculations"][0]["operation"] = "cp2k.vibrational"
    parsed = CalculationPlan.from_mapping(payload)
    issues = parsed.validate()
    assert issues
    assert any("cp2k.vibrational" in issue for issue in issues)


@pytest.mark.parametrize("output_name", ["../vibrations.out", "nested/vibrations.out", "C:\\temp\\vib.out"])
def test_vibrational_output_name_must_be_a_safe_basename(tmp_path: Path, output_name: str):
    payload = _plan(
        tmp_path / "structure.extxyz",
        operation="cp2k.vibrational_analysis",
    )
    payload["calculations"][0]["output_files"]["vibrational_analysis"] = output_name
    parsed = CalculationPlan.from_mapping(payload)
    issues = parsed.validate()
    assert any(
        "output_files.vibrational_analysis must be a safe basename" in issue
        for issue in issues
    )
