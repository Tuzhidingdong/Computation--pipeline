from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from pipeline_contracts.integrations.data_analysis import wrap_cp2k_output_reader
from pipeline_contracts.collection_and_parser_adapter import (
    CP2KSummaryError,
    OutputCollectionError,
    extract_standardized_cp2k_artifact_summary,
    extract_standardized_cp2k_summary,
    plan_output_collection,
)


def _write(root: Path, name: str, content: bytes = b"payload") -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_geo_opt_collection_requires_primary_and_optimized_geometry_and_registers_logs(tmp_path: Path) -> None:
    output = _write(tmp_path, "cp2k.out", b"CP2K output")
    geometry = _write(tmp_path, "optimized_structure.xyz", b"2\noptimized\nH 0 0 0\nH 1 0 0\n")
    stdout = _write(tmp_path, "slurm-11.out", b"stdout")
    scratch = _write(tmp_path, "huge.wfn", b"not requested")

    plan = plan_output_collection(
        "GEO_OPT",
        postprocessing={"slurm_stdout": {"required": False}},
        available_files=[
            {"role": "cp2k_output", "path": output.name},
            {"role": "optimized_structure", "path": geometry.name},
            {"role": "slurm_stdout", "path": stdout.name},
            {"role": "wfn", "path": scratch.name},
        ],
        output_root=tmp_path,
    )

    assert plan["required_roles"] == ["cp2k_output", "optimized_structure"]
    assert plan["optional_roles"] == ["slurm_stdout", "slurm_stderr"]
    assert {item["role"] for item in plan["files_to_collect"]} == {
        "cp2k_output", "optimized_structure", "slurm_stdout"
    }
    assert plan["files_to_register"][1]["registration_role"] == "optimized_structure"
    assert plan["missing_required_roles"] == []
    assert any(item["path"] == scratch.name for item in plan["excluded_files"])
    assert plan["total_bytes"] == output.stat().st_size + geometry.stat().st_size + stdout.stat().st_size


def test_energy_requires_only_main_output_and_explicit_spectrum_request_is_required(tmp_path: Path) -> None:
    _write(tmp_path, "energy.out", b"energy")
    _write(tmp_path, "molecule.pdos", b"spectrum")
    plan = plan_output_collection(
        "ENERGY",
        declared_outputs={"cp2k_output": "energy.out"},
        postprocessing=[{"role": "pdos_spectrum", "required": True}],
        available_files={"cp2k_output": "energy.out", "pdos": "molecule.pdos"},
        output_root=tmp_path,
    )
    assert plan["required_roles"] == ["cp2k_output", "pdos"]
    assert plan["missing_required_roles"] == []
    assert {item["role"] for item in plan["files_to_register"]} == {"cp2k_output", "pdos"}


def test_pdos_and_cube_roles_allow_multiple_declared_derived_files(tmp_path: Path) -> None:
    _write(tmp_path, "alpha.pdos", b"alpha")
    _write(tmp_path, "beta.pdos", b"beta")
    _write(tmp_path, "density.cube", b"density")
    _write(tmp_path, "potential.cube", b"potential")
    pdos = plan_output_collection(
        "PDOS",
        available_files=[
            {"role": "cp2k_output", "path": _write(tmp_path, "pdos.out").name},
            {"role": "pdos", "path": "alpha.pdos"},
            {"role": "pdos", "path": "beta.pdos"},
        ],
        output_root=tmp_path,
    )
    cube = plan_output_collection(
        "CUBE",
        available_files=[
            {"role": "cp2k_output", "path": _write(tmp_path, "cube.out").name},
            {"role": "cube", "path": "density.cube"},
            {"role": "cube", "path": "potential.cube"},
        ],
        output_root=tmp_path,
    )
    assert [item["path"] for item in pdos["files_to_collect"] if item["role"] == "pdos"] == ["alpha.pdos", "beta.pdos"]
    assert [item["path"] for item in cube["files_to_collect"] if item["role"] == "cube"] == ["density.cube", "potential.cube"]


def test_aimd_pdos_and_cube_receive_task_specific_role_plans() -> None:
    aimd = plan_output_collection("AIMD")
    pdos = plan_output_collection("PDOS")
    cube = plan_output_collection("CUBE")
    assert "trajectory" in aimd["required_roles"]
    assert "pdos" in pdos["required_roles"]
    assert "cube" in cube["required_roles"]
    assert all("cp2k_output" in item["required_roles"] for item in (aimd, pdos, cube))


def test_missing_required_outputs_are_reported_as_blockers(tmp_path: Path) -> None:
    _write(tmp_path, "energy.out")
    plan = plan_output_collection(
        "GEO_OPT",
        available_files={"cp2k_output": "energy.out"},
        output_root=tmp_path,
    )
    assert plan["missing_required_roles"] == ["optimized_structure"]
    assert {item["code"] for item in plan["blockers"]} == {"REQUIRED_OUTPUT_MISSING"}


def test_sha256_is_recomputed_and_a_declared_mismatch_is_rejected(tmp_path: Path) -> None:
    path = _write(tmp_path, "energy.out", b"actual bytes")
    plan = plan_output_collection(
        "ENERGY", available_files={"cp2k_output": {"path": path.name}}, output_root=tmp_path
    )
    assert plan["files_to_collect"][0]["sha256"] == hashlib.sha256(b"actual bytes").hexdigest()
    with pytest.raises(OutputCollectionError, match="does not match"):
        plan_output_collection(
            "ENERGY",
            available_files={"cp2k_output": {"path": path.name, "sha256": "0" * 64}},
            output_root=tmp_path,
        )


def test_path_escape_and_symlink_candidates_are_rejected(tmp_path: Path) -> None:
    root = tmp_path / "out"
    root.mkdir()
    outside = _write(tmp_path, "outside.out", b"outside")
    with pytest.raises(OutputCollectionError, match="escapes"):
        plan_output_collection("ENERGY", available_files={"cp2k_output": str(outside)}, output_root=root)

    link = root / "linked.out"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not permitted on this runner")
    with pytest.raises(OutputCollectionError, match="symbolic link"):
        plan_output_collection("ENERGY", available_files={"cp2k_output": link.name}, output_root=root)


def test_collection_size_limits_skip_optional_but_block_required(tmp_path: Path) -> None:
    _write(tmp_path, "energy.out", b"123456")
    _write(tmp_path, "stdout.txt", b"abcdef")
    limited = plan_output_collection(
        "ENERGY",
        available_files={"cp2k_output": "energy.out", "slurm_stdout": "stdout.txt"},
        output_root=tmp_path,
        max_file_bytes=20,
        max_total_bytes=8,
    )
    assert [item["role"] for item in limited["files_to_collect"]] == ["cp2k_output"]
    assert any(item["code"] == "OPTIONAL_OUTPUT_EXCEEDS_TOTAL_LIMIT" for item in limited["warnings"])

    blocked = plan_output_collection(
        "ENERGY", available_files={"cp2k_output": "energy.out"}, output_root=tmp_path,
        max_file_bytes=4,
    )
    assert any(item["code"] == "REQUIRED_OUTPUT_EXCEEDS_FILE_LIMIT" for item in blocked["blockers"])


def test_user_exclusions_can_block_an_explicitly_required_role(tmp_path: Path) -> None:
    _write(tmp_path, "energy.out", b"energy")
    plan = plan_output_collection(
        "ENERGY", available_files={"cp2k_output": "energy.out"}, output_root=tmp_path,
        excluded_patterns=["energy.out"],
    )
    assert any(item["code"] == "REQUIRED_OUTPUT_EXCLUDED" for item in plan["blockers"])


def test_parser_keyword_signature_compatibility_and_pre_resolved_path(tmp_path: Path) -> None:
    path = _write(tmp_path, "cp2k.out", b"PROGRAM ENDED AT now")
    observed: dict[str, object] = {}

    def modern_parser(*, log_path: Path, run_type: str | None = None) -> dict[str, object]:
        observed["path"] = log_path
        observed["run_type"] = run_type
        return {"cp2k_version": "2025.2", "scf_converged": True}

    summary = extract_standardized_cp2k_summary(path, parser=modern_parser, run_type="GEO_OPT")
    assert observed["path"] == path.resolve()
    assert observed["run_type"] == "GEO_OPT"
    assert summary["cp2k_version"] == "2025.2"
    assert summary["program_normal_termination"] is True
    assert summary["scf_converged"] is True
    assert summary["sources"]["cp2k_version"].startswith("parser:")


def test_legacy_single_positional_parser_signature_is_supported(tmp_path: Path) -> None:
    path = _write(tmp_path, "legacy.out", b"")
    observed: list[Path] = []

    def legacy_parser(cp2k_file: Path) -> dict[str, object]:
        observed.append(cp2k_file)
        return {"total_energy_ha": -1.25, "scf_steps": 9}

    summary = extract_standardized_cp2k_summary(path, parser=legacy_parser)
    assert observed == [path.resolve()]
    assert summary["total_energy_ha"] == -1.25
    assert summary["total_energy_ev"] == pytest.approx(-1.25 * 27.211386245988)
    assert summary["scf_steps"] == 9


def test_text_fallback_extracts_only_explicit_cp2k_evidence() -> None:
    output = """CP2K version 2025.2
SCF run converged in 14 steps
ENERGY| Total FORCE_EVAL ( QS ) energy [a.u.]: -123.456D+00
OPTIMIZATION STEP: 2
OPTIMIZATION STEP: 3
GEOMETRY OPTIMIZATION COMPLETED
PROGRAM ENDED AT 2026-12-04 12:00:00
WARNING | a non-fatal diagnostic
"""
    summary = extract_standardized_cp2k_summary(
        output_text=output,
        input_parameters={"xc": "PBE", "cutoff_ry": 500},
    )
    assert summary["cp2k_version"] == "2025.2"
    assert summary["program_normal_termination"] is True
    assert summary["scf_converged"] is True
    assert summary["geometry_optimization_completed"] is True
    assert summary["total_energy_ha"] == -123.456
    assert summary["total_energy_ev"] == pytest.approx(-123.456 * 27.211386245988)
    assert summary["scf_steps"] == 14
    assert summary["optimization_steps"] == 3
    assert summary["method_parameters"] == {"xc": "PBE", "cutoff_ry": 500}
    assert any(item["code"] == "CP2K_OUTPUT_WARNING" for item in summary["warnings"])


def test_structured_and_parser_warnings_are_transparent_and_missing_fields_stay_none(tmp_path: Path) -> None:
    path = _write(tmp_path, "partial.out", b"")

    def parser(output_path: Path) -> dict[str, object]:
        return {
            "cp2k_version": "2025.1",
            "warnings": [{"code": "UPSTREAM_PARTIAL", "message": "parser returned partial data"}],
        }

    summary = extract_standardized_cp2k_summary(
        path,
        parser=parser,
        structured_result={"total_energy": -88.0, "warnings": ["structured caution"]},
    )
    assert summary["cp2k_version"] == "2025.1"
    assert summary["total_energy_ha"] is None  # unitless generic energy is not guessed
    assert summary["program_normal_termination"] is None
    assert summary["scf_converged"] is None
    assert summary["geometry_optimization_completed"] is None
    assert summary["method_parameters"] is None
    assert "total_energy_ha" in summary["unreported_fields"]
    assert any(item.get("code") == "UPSTREAM_PARTIAL" for item in summary["warnings"])
    assert any(item.get("message") == "structured caution" for item in summary["warnings"])


def test_method_parameters_can_be_read_from_explicit_cp2k_input_text() -> None:
    summary = extract_standardized_cp2k_summary(
        output_text="CP2K version 2025.2",
        input_text="""&GLOBAL
 RUN_TYPE GEO_OPT
&END GLOBAL
&FORCE_EVAL
 METHOD QS
&END FORCE_EVAL
&END
CUTOFF 600
EPS_SCF 1.0E-6
""",
    )
    assert summary["method_parameters"] == {
        "run_type": "GEO_OPT", "cutoff": "600", "eps_scf": "1.0E-6"
    }


def test_summary_rejects_symlinked_output_and_allowed_root_escape(tmp_path: Path) -> None:
    root = tmp_path / "allowed"
    root.mkdir()
    outside = _write(tmp_path, "outside.out", b"PROGRAM ENDED AT")
    with pytest.raises(CP2KSummaryError, match="escapes"):
        extract_standardized_cp2k_summary(outside, allowed_root=root)
    link = root / "linked.out"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not permitted on this runner")
    with pytest.raises(CP2KSummaryError, match="symbolic link"):
        extract_standardized_cp2k_summary(link)


def test_cp2k_pipe_version_banner_extracts_numeric_version() -> None:
    summary = extract_standardized_cp2k_summary(
        output_text=" CP2K| version string: CP2K version 2026.1 (Development Version)\n"
    )
    assert summary["cp2k_version"] == "2026.1"


@pytest.mark.parametrize(
    ("unit_marker", "separator"),
    [
        ("[hartree]", ": "),
        ("[hartree]", " "),
        ("[a.u.]", ": "),
        ("(a.u.)", ": "),
    ],
)
def test_cp2k_explicit_energy_dialects_are_read_from_verified_output_bytes(
    tmp_path: Path, unit_marker: str, separator: str
) -> None:
    raw = (
        "CP2K version 2025.2\\n"
        f"ENERGY| Total FORCE_EVAL ( QS ) energy {unit_marker}{separator}-7.250000D+00\\n"
        "PROGRAM ENDED AT 2026-12-04 12:00:00\\n"
    ).encode("utf-8")
    output = _write(tmp_path, "cp2k-2025-output.out", raw)
    record = {
        "artifact_id": "ART-CP2K-OUTPUT-01",
        "schema_version": "1.0.0",
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size_bytes": len(raw),
        "format_id": "cp2k_output",
        "source_class": "computational_output",
        "parent_artifact_ids": [],
        "storage_mode": "local_copy",
        "stored_relative_path": output.name,
    }

    class VerifiedArtifactAPI:
        supports_dft_analysis = False

        def read_artifact_record(self, project_root, artifact_id):
            assert artifact_id == record["artifact_id"]
            return dict(record)

        def load_artifact_record(self, project_root, artifact_id):
            return self.read_artifact_record(project_root, artifact_id)

        def resolve_artifact_path(self, project_root, artifact_id):
            return output

        def open_artifact(self, project_root, artifact_id):
            return output.open("rb")

    summary = extract_standardized_cp2k_artifact_summary(
        record["artifact_id"],
        data_analysis_api=VerifiedArtifactAPI(),
        project_root=tmp_path,
    )
    assert summary["cp2k_version"] == "2025.2"
    assert summary["total_energy_ha"] == pytest.approx(-7.25)
    assert summary["total_energy_ev"] == pytest.approx(-7.25 * 27.211386245988)
    assert summary["sources"]["total_energy_ha"] == "output_text:force_eval_energy_au"


@pytest.mark.parametrize("signature_kind", ["end", "endpos", "text_only"])
def test_cp2k_output_reader_bridges_match_program_info_signature(monkeypatch, signature_kind: str) -> None:
    import sys
    import types

    observed = {}
    blocks = types.ModuleType("cp2k_output_tools.blocks")
    if signature_kind == "end":
        def matcher(text, end=None):
            observed["bound"] = end
            return text[:end]
    elif signature_kind == "endpos":
        def matcher(text, endpos=None):
            observed["bound"] = endpos
            return text[:endpos]
    else:
        def matcher(text):
            observed["bound"] = None
            return text
    blocks.match_program_info = matcher
    blocks.builtin_matchers = [matcher]
    package = types.ModuleType("cp2k_output_tools")
    package.__path__ = []
    monkeypatch.setitem(sys.modules, "cp2k_output_tools", package)
    monkeypatch.setitem(sys.modules, "cp2k_output_tools.blocks", blocks)

    def upstream_reader(path, *, format_id):
        import importlib
        api = importlib.import_module("cp2k_output_tools.blocks")
        return api.match_program_info("sample", end=6)

    wrapped = wrap_cp2k_output_reader(upstream_reader)
    assert wrapped("unused.out", format_id="cp2k_output") == "sample"
    assert observed["bound"] == (None if signature_kind == "text_only" else 6)
    assert blocks.match_program_info is matcher
    assert blocks.builtin_matchers == [matcher]
