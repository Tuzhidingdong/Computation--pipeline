"""Single-target Evidence Review scope isolation and Owner fact confirmation.

All fixtures are generic SYNTHETIC_TEST inputs; no chemistry-system identity is
embedded in production code or here.
"""
from __future__ import annotations

from copy import deepcopy
import contextlib
import hashlib
import io
import json
from pathlib import Path
import runpy

import pytest

from pipeline_contracts.project_pipeline import ProjectPipeline
from pipeline_contracts.scientific_planning.bundle import canonical_sha256

_HELPERS = runpy.run_path(str(Path(__file__).with_name("test_manifest_evidence_review.py")))
_base_manifest = _HELPERS["_base_manifest"]
_evidence = _HELPERS["_evidence"]
_claim = _HELPERS["_claim"]
_planning_input = _HELPERS["_planning_input"]
PROJECT_ID = _HELPERS["PROJECT_ID"]

_FACTORY = (
    "pipeline_contracts.scientific_planning.owner_authorizer:"
    "build_local_owner_authorizer_integration"
)


def _target(target_id: str, evidence_id: str) -> dict:
    return {
        "target_id": target_id,
        "name": f"SYNTHETIC_TEST target {target_id}",
        "model_type": "MOLECULE",
        "smiles": "C",
        "evidence_ids": [evidence_id],
    }


def _multi_target_manifest(*, unconfirmed_in_selected: bool = False) -> dict:
    manifest = _base_manifest()
    for target_id, evidence_id in (
        ("target-a", "ev-target-a"),
        ("target-b", "ev-target-b"),
        ("target-c", "ev-target-c"),
    ):
        manifest["evidence"].append(_evidence(evidence_id, 10 + len(manifest["evidence"])))
    manifest["model_targets"] = [
        _target("target-a", "ev-target-a"),
        _target("target-b", "ev-target-b"),
        _target("target-c", "ev-target-c"),
    ]
    # Other targets carry one confirmed, one unconfirmed source-backed and one
    # source-less claim. None may block the selected target A.
    manifest["claims"].extend([
        {**_claim("model_requirements.smiles_b", "CCO", "ev-target-b", "UNCONFIRMED"),
         "target_id": "target-b"},
        {**_claim("model_requirements.smiles_c", "CCC", "ev-target-c", "EXTRACTED"),
         "target_id": "target-c"},
        {**_claim("model_requirements.seed_c", 7, "ev-target-c", "CONFIRMED"),
         "target_id": "target-c", "evidence_ids": []},
    ])
    if unconfirmed_in_selected:
        manifest["claims"].append({
            **_claim("model_requirements.charge_a", 1, "ev-target-a", "EXTRACTED"),
            "target_id": "target-a",
        })
    return manifest


def _items(package: dict, category: str | None = None) -> list[dict]:
    return [
        item for item in package.get("review_items") or []
        if category is None or item.get("category") == category
    ]


def _build(manifest: dict, *, selected_target_id: str | None = None) -> dict:
    return _HELPERS["_build"](
        manifest, _planning_input(manifest),
        selected_target_id=selected_target_id,
        selected_target_evidence_ids=(
            ["ev-target-a"] if selected_target_id == "target-a" else []
        ),
    )


def test_full_review_blocks_all_targets_without_selection():
    package = _build(_multi_target_manifest())
    assert package["target_scope"]["selection_bound"] is False
    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"
    assert any(
        item.get("category") in {"SOURCE_BACKED_FACT", "SOURCE_EVIDENCE_MISSING"}
        and item.get("blocks_evidence_review")
        for item in _items(package)
    )


def test_single_target_scope_isolates_other_target_items():
    package = _build(_multi_target_manifest(), selected_target_id="target-a")
    assert package["target_scope"]["selection_bound"] is True
    out_of_scope = [
        item for item in _items(package)
        if item.get("target_scope_status") == "OUT_OF_SELECTED_TARGET_SCOPE"
    ]
    assert out_of_scope
    assert all(item.get("blocks_evidence_review") is False for item in out_of_scope)
    # The full audit trail is retained, never discarded.
    assert len(package["review_items"]) >= len(_items(_build(_multi_target_manifest())))
    # Global gates are never scoped away.
    assert all(
        item.get("blocks_evidence_review") is True
        for item in _items(package, "SOURCE_CONFLICT")
    )


def test_source_backed_unconfirmed_exposes_required_decision():
    package = _build(
        _multi_target_manifest(unconfirmed_in_selected=True),
        selected_target_id="target-a",
    )
    facts = [
        item for item in _items(package, "SOURCE_BACKED_FACT")
        if item.get("selected_target_id") == "target-a"
        and item.get("target_scope_status") == "TARGET_REFERENCED"
        and (item.get("current_state") or {}).get("resolution_status") == "SOURCE_BACKED_UNCONFIRMED"
    ]
    assert facts, package["gate"]
    for item in facts:
        assert item.get("blocks_evidence_review") is True
        decision = item.get("required_decision")
        assert isinstance(decision, dict)
        assert decision.get("type") == "EXPLICIT_OWNER_FACT_CONFIRMATION"
        assert decision.get("item_id") == item["item_id"]
        assert decision.get("field_path") == item["field_path"]
        assert len(str(decision.get("evidence_review_sha256") or "")) == 64


def _real_run(tmp_path: Path, manifest: dict) -> tuple[ProjectPipeline, str, str]:
    source_bytes = b"SYNTHETIC_TEST frozen source bytes\n"
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    manifest["source_document"]["sha256"] = source_sha
    manifest["source_document"]["size_bytes"] = len(source_bytes)

    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    run_id = pipeline.lifecycle.create(PROJECT_ID, manifest)
    run_root = pipeline._run_root(run_id)
    run_root.mkdir(parents=True, exist_ok=True)
    source = run_root / "source" / "synthetic-frozen.docx"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(source_bytes)
    manifest_path = run_root / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    pipeline.lifecycle.transition(
        run_id, "DOCX_INGEST", "COMPLETED",
        outputs={"source_docx": str(source), "source_sha256": source_sha,
                 "source_size_bytes": source.stat().st_size},
    )
    pipeline.lifecycle.transition(run_id, "PLAN_COMPILE", "COMPLETED")
    pipeline.lifecycle.transition(run_id, "EVIDENCE_REVIEW", "RUNNING", outputs={})
    inventory = pipeline.build_structure_inventory(run_id)
    selected = next(
        row["target_id"] for row in inventory["inventory"]["targets"]
        if "target-a" in str(row.get("name") or "")
    )
    pipeline.select_structure_targets(
        run_id, mode="SPECIFIED", target_ids=[selected],
        selected_by="SYNTHETIC_TEST owner",
        rationale="SYNTHETIC_TEST selects target A only.",
        expected_inventory_sha256=inventory["inventory_sha256"],
    )
    return pipeline, run_id, selected


def _cli(argv: list[str]) -> dict:
    from pipeline_contracts.cli import main as cli_main
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli_main(argv)
    payload = json.loads(out.getvalue())
    assert code == 0, (code, payload)
    return payload


def _fact_item(package: dict, selected_target_id: str) -> dict:
    for item in _items(package, "SOURCE_BACKED_FACT"):
        if (
            item.get("selected_target_id") == selected_target_id
            and item.get("target_scope_status") == "TARGET_REFERENCED"
            and (item.get("current_state") or {}).get("resolution_status") == "SOURCE_BACKED_UNCONFIRMED"
            and item.get("blocks_evidence_review")
        ):
            return item
    raise AssertionError("no in-scope pending Source-backed fact item")


def test_cli_owner_fact_confirmation_unblocks_exact_item(tmp_path):
    pipeline, run_id, selected_id = _real_run(
        tmp_path, _multi_target_manifest(unconfirmed_in_selected=True)
    )
    try:
        initial = pipeline.build_manifest_evidence_review(run_id)["package"]
        item = _fact_item(initial, selected_id)
        digest = item["required_decision"]["evidence_review_sha256"]

        result = _cli([
            "project", "confirm-evidence-fact", run_id,
            "--state-db", str(tmp_path / "workflow.sqlite"),
            "--output-root", str(tmp_path / "runs"),
            "--target-id", selected_id,
            "--item-id", item["item_id"],
            "--evidence-review-sha256", digest,
            "--owner-identity", "SYNTHETIC_TEST owner",
            "--owner-authority", "PROJECT_OWNER",
            "--authorization-ref", "SYNTHETIC_TEST fact confirmation request",
            "--rationale", "SYNTHETIC_TEST explicitly confirms this exact source-backed fact",
            "--integration-factory", _FACTORY,
            "--confirm-owner-decision",
        ])
        assert result["status"] == "FACT_OWNER_CONFIRMATION_RECORDED"
        refreshed = result["evidence_review"]["package"]
        updated = next(
            row for row in _items(refreshed) if row["item_id"] == item["item_id"]
        )
        assert updated["blocks_evidence_review"] is False
        assert updated["fact_confirmation_status"] == "OWNER_CONFIRMED_FACT"
        assert (updated["current_state"] or {}).get("resolution_status") == "SOURCE_CONFIRMED_BY_OWNER"
    finally:
        pipeline.close()


@pytest.mark.parametrize("mutation", ["bad_sha", "wrong_target", "missing_evidence"])
def test_fact_confirmation_is_fail_closed(tmp_path, mutation):
    pipeline, run_id, selected_id = _real_run(
        tmp_path, _multi_target_manifest(unconfirmed_in_selected=True)
    )
    try:
        initial = pipeline.build_manifest_evidence_review(run_id)["package"]
        item = _fact_item(initial, selected_id)
        digest = item["required_decision"]["evidence_review_sha256"]
        target_id = "target-a"
        sha = digest
        if mutation == "bad_sha":
            sha = "0" * 64
        elif mutation == "wrong_target":
            target_id = "target-b"
        if mutation in {"bad_sha", "wrong_target"}:
            with pytest.raises((ValueError, PermissionError)):
                pipeline.confirm_evidence_fact(
                    run_id, target_id=(selected_id if mutation != "wrong_target" else target_id),
                    item_id=item["item_id"],
                    evidence_review_sha256=sha,
                    owner_identity="SYNTHETIC_TEST owner",
                    owner_authority="PROJECT_OWNER",
                    authorization_ref="SYNTHETIC_TEST tampered request",
                    rationale="SYNTHETIC_TEST must be rejected",
                    owner_authorizer=lambda **_kwargs: (_ for _ in ()).throw(
                        AssertionError("authorizer must not be invoked")
                    ),
                )
        if mutation == "missing_evidence":
            # A source-less item can never enter the fact-confirmation channel.
            source_less = next(
                row for row in _items(initial, "SOURCE_EVIDENCE_MISSING")
                if not row.get("evidence_ref_ids")
            )
            with pytest.raises(ValueError, match="SOURCE_EVIDENCE_MISSING"):
                pipeline.confirm_evidence_fact(
                    run_id, target_id=selected_id, item_id=source_less["item_id"],
                    evidence_review_sha256="1" * 64,
                    owner_identity="SYNTHETIC_TEST owner",
                    owner_authority="PROJECT_OWNER",
                    authorization_ref="SYNTHETIC_TEST tampered request",
                    rationale="SYNTHETIC_TEST must be rejected",
                    owner_authorizer=lambda **_kwargs: {},
                )
    finally:
        pipeline.close()
