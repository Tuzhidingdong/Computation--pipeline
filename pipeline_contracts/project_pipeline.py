def _adapt_model_recipe_dag_candidate_outputs(
    dag_result: Mapping[str, Any],
    *,
    recipe: Mapping[str, Any],
    output_dir: str | Path,
) -> dict:
    """Adapt only real typed structure outputs; never relabel a review-package JSON as a structure."""
    from .scientific_planning.bundle import canonical_sha256

    if dag_result.get("status") != "CANDIDATES_READY_FOR_REVIEW":
        raise ValueError("only a CANDIDATES_READY_FOR_REVIEW DAG result can enter candidate handoff")
    raw_candidates = dag_result.get("candidate_structures")
    if not isinstance(raw_candidates, list) or not raw_candidates:
        raise ValueError("DAG result has no candidate_structures array")

    root = Path(output_dir).expanduser().resolve(strict=True)
    refs = list(recipe.get("input_artifact_refs") or []) + list(recipe.get("source_artifact_refs") or [])
    refs_by_id: dict[str, dict[str, Any]] = {}
    for ref in refs:
        if not isinstance(ref, Mapping):
            raise ValueError("ModelRecipe Artifact ObjectRef is malformed")
        artifact_id = str(ref.get("object_id") or "")
        digest = str(ref.get("sha256") or "").lower()
        if not artifact_id or ref.get("object_type") != "DataAnalysisArtifact" or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("ModelRecipe parent must be a SHA-bound DataAnalysisArtifact ObjectRef")
        if artifact_id in refs_by_id and refs_by_id[artifact_id] != dict(ref):
            raise ValueError(f"conflicting ModelRecipe Artifact references for {artifact_id!r}")
        refs_by_id[artifact_id] = dict(ref)

    steps = recipe.get("construction_steps")
    if not isinstance(steps, list):
        raise ValueError("ModelRecipe construction_steps are missing")
    steps_by_id = {
        str(step.get("step_id")): dict(step)
        for step in steps if isinstance(step, Mapping) and step.get("step_id")
    }
    composition = recipe.get("composition")
    if not isinstance(composition, Mapping) or not composition:
        raise ValueError("ModelRecipe has no explicit composition to verify against the structure read-back")
    normalized_composition = {}
    for element, count in composition.items():
        if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
            raise ValueError(f"ModelRecipe composition count for {element!r} is not a positive integer")
        normalized_composition[str(element)] = count
    expected_atom_count = sum(normalized_composition.values())

    coordination_route = str(recipe.get("model_type") or "").upper() == "COORDINATION_COMPLEX"
    topology = recipe.get("topology")
    if not coordination_route and (
        not isinstance(topology, Mapping) or not isinstance(topology.get("bonds"), list)
    ):
        raise ValueError("ModelRecipe has no explicit atom-indexed topology bond list for candidate review")

    expected_validators = (
        {"validate_coordination_complex_build"}
        if coordination_route
        else {"validate_candidate_geometry", "validate_candidate_topology"}
    )
    adapted = []
    seen_ids = set()
    for index, raw in enumerate(raw_candidates):
        if not isinstance(raw, Mapping):
            raise ValueError(f"candidate_structures[{index}] is not a typed output record")
        candidate_id = str(raw.get("candidate_id") or "")
        if not candidate_id or candidate_id in seen_ids:
            raise ValueError("typed DAG candidate output is missing a unique candidate_id")
        seen_ids.add(candidate_id)
        if str(raw.get("candidate_state") or "").upper() not in {"CANDIDATE", "VALIDATED_CANDIDATE", "REVIEW_READY"}:
            raise ValueError(f"{candidate_id}: typed output is not an unapproved review candidate")
        if raw.get("data_type") != "structure_candidate":
            raise ValueError(
                f"{candidate_id}: DAG output data_type={raw.get('data_type')!r} is not an atomic structure_candidate; "
                "review-candidate package JSON cannot be registered as a structure Artifact"
            )
        format_id = str(raw.get("format_id") or "")
        if not format_id or "json" in format_id.casefold():
            raise ValueError(f"{candidate_id}: typed output format is not a direct structure format")
        raw_path = Path(str(raw.get("path") or "")).expanduser()
        if not raw_path.is_file() or raw_path.is_symlink():
            raise ValueError(f"{candidate_id}: typed candidate path is not a regular non-symlink structure file")
        path = raw_path.resolve(strict=True)
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"{candidate_id}: typed candidate structure is outside the declared DAG output directory") from exc
        structure_sha = _sha256(path).lower()
        if not re.fullmatch(r"[0-9a-f]{64}", str(raw.get("sha256") or "").lower()) or structure_sha != str(raw.get("sha256")).lower():
            raise ValueError(f"{candidate_id}: typed candidate structure bytes do not match its output SHA-256")

        validation = raw.get("validation")
        if not isinstance(validation, Mapping) or validation.get("status") != "PASS":
            raise ValueError(f"{candidate_id}: DAG output validation is not PASS")
        provenance = raw.get("provenance")
        if not isinstance(provenance, Mapping):
            raise ValueError(f"{candidate_id}: DAG output provenance is missing")
        step_id = str(provenance.get("step_id") or "")
        step = steps_by_id.get(step_id)
        if step is None or str(step.get("operation_id") or "") != str(provenance.get("operation_id") or ""):
            raise ValueError(f"{candidate_id}: output provenance does not resolve to one exact ModelRecipe step")
        parameters = dict(step.get("parameters") or {})
        if canonical_sha256(parameters) != str(provenance.get("parameters_sha256") or ""):
            raise ValueError(f"{candidate_id}: step parameter fingerprint differs from the immutable ModelRecipe")
        operation_version = str(provenance.get("operation_version") or "")
        provider_id = str(provenance.get("provider_id") or "")
        if not provider_id or not operation_version:
            raise ValueError(f"{candidate_id}: registered provider/operation version provenance is incomplete")

        independent_reports = raw.get("independent_validation_reports")
        if not isinstance(independent_reports, list):
            raise ValueError(f"{candidate_id}: independent_validation_reports is missing")
        reports_by_id = {}
        report_source_ids = None
        builder_request_ids = set()
        candidate_definition_hashes = set()
        for report in independent_reports:
            if not isinstance(report, Mapping):
                raise ValueError(f"{candidate_id}: independent validator receipt is not an object")
            validator_id = str(report.get("validator_id") or "")
            if validator_id not in expected_validators or validator_id in reports_by_id:
                continue
            if report.get("status") != "PASS" or str(report.get("candidate_id") or "") != candidate_id:
                raise ValueError(f"{candidate_id}: {validator_id} did not PASS this exact candidate")
            if str((report.get("output_sha256s") or {}).get("builder_structure") or "").lower() != structure_sha:
                raise ValueError(f"{candidate_id}: {validator_id} did not validate the exact structure output bytes")
            source_ids = sorted({
                str(value) for value in (report.get("input_ids") or {}).get("source_artifact_ids", []) if str(value)
            })
            if not source_ids:
                raise ValueError(f"{candidate_id}: {validator_id} report has no source Artifact lineage")
            if report_source_ids is None:
                report_source_ids = source_ids
            elif report_source_ids != source_ids:
                raise ValueError(f"{candidate_id}: Geometry and Topology reports have different source Artifact lineage")
            request_id = str(report.get("builder_request_id") or "")
            candidate_sha = str((report.get("input_sha256s") or {}).get("candidate") or "").lower()
            if not request_id or not re.fullmatch(r"[0-9a-f]{64}", candidate_sha):
                raise ValueError(f"{candidate_id}: {validator_id} report does not pin the Builder request/candidate definition")
            builder_request_ids.add(request_id)
            candidate_definition_hashes.add(candidate_sha)
            reports_by_id[validator_id] = dict(report)
        if set(reports_by_id) != expected_validators:
            requirement = (
                "the composite coordination topology/geometry/steric/charge/stoichiometry PASS report"
                if coordination_route else
                "both independent Geometry and Topology PASS reports"
            )
            raise ValueError(f"{candidate_id}: {requirement} is required")
        if len(builder_request_ids) != 1 or len(candidate_definition_hashes) != 1:
            raise ValueError(f"{candidate_id}: independent validation reports do not share candidate/Builder identity")
        source_ids = report_source_ids or []
        missing_parents = sorted(set(source_ids) - set(refs_by_id))
        if missing_parents:
            raise ValueError(f"{candidate_id}: validator reports reference ModelRecipe parents that are not declared: {missing_parents}")
        source_artifacts = [
            {"artifact_id": artifact_id, "sha256": refs_by_id[artifact_id]["sha256"],
             "object_type": "DataAnalysisArtifact"}
            for artifact_id in source_ids
        ]
        topology_path_value = raw.get("topology_path")
        if coordination_route:
            if not isinstance(topology_path_value, str) or not topology_path_value:
                raise ValueError(f"{candidate_id}: coordination candidate requires its explicit typed topology sidecar.")
            topology_path = Path(topology_path_value).expanduser()
            if topology_path.is_symlink() or not topology_path.is_file():
                raise ValueError(f"{candidate_id}: coordination topology sidecar must be a regular non-symlink file.")
            topology_path = topology_path.resolve(strict=True)
            try:
                topology_path.relative_to(root)
            except ValueError as exc:
                raise ValueError(f"{candidate_id}: coordination topology sidecar escaped the DAG output directory.") from exc
            topology = _load_json(topology_path)
            if not isinstance(topology, Mapping) or not isinstance(topology.get("bonds"), list):
                raise ValueError(f"{candidate_id}: coordination review topology must contain an explicit atom-indexed bonds list.")
            for bond in topology["bonds"]:
                if (
                    not isinstance(bond, Mapping)
                    or str(bond.get("atom1") or "") == str(bond.get("atom2") or "")
                    or not str(bond.get("atom1") or "")
                    or not str(bond.get("atom2") or "")
                ):
                    raise ValueError(f"{candidate_id}: coordination review topology contains an invalid atom edge.")
            topology_path_value = str(topology_path)
        else:
            topology_path = Path(str(topology_path_value or "")).expanduser() if topology_path_value else None
            if topology_path is not None:
                topology_path = topology_path.resolve(strict=True)
                try:
                    topology_path.relative_to(root)
                except ValueError as exc:
                    raise ValueError(f"{candidate_id}: topology sidecar escaped the DAG output directory.") from exc
                topology = _load_json(topology_path)
            else:
                topology = deepcopy(dict(recipe.get("topology") or {}))
        adapted.append({
            "candidate_id": candidate_id,
            "path": str(path),
            "sha256": structure_sha,
            "format_id": format_id,
            "builder_id": provider_id,
            "builder_version": operation_version,
            "parameters": parameters,
            "random_seed": parameters.get("random_seed"),
            "source_artifacts": source_artifacts,
            "validation": dict(validation),
            "atom_count": expected_atom_count,
            "composition": normalized_composition,
            "topology": deepcopy(dict(topology)),
            "topology_path": topology_path_value,
            "coordination": deepcopy(raw.get("coordination") or []),
            "independent_validation_reports": [
                reports_by_id[validator_id] for validator_id in sorted(expected_validators)
            ],
            "candidate_sha256": next(iter(candidate_definition_hashes)),
            "builder_request_id": next(iter(builder_request_ids)),
            "data_analysis_artifact_ref": deepcopy(raw.get("data_analysis_artifact_ref") or validation.get("data_analysis_artifact_ref")),
            "dag_output_id": raw.get("output_id"),
            "dag_output_provenance": deepcopy(dict(provenance)),
        })

    if not adapted:
        raise ValueError("typed ModelRecipe DAG produced no structure-backed candidates")
    return {
        "status": "STRUCTURES_BUILT",
        "candidate_structures": adapted,
        "provenance": {
            **dict(dag_result.get("provenance") or {}),
            "dag_dispatcher_status": "CANDIDATES_READY_FOR_REVIEW",
            "dag_step_receipts": deepcopy(dag_result.get("step_receipts") or []),
            "dag_step_states": deepcopy(dag_result.get("step_states") or {}),
            "dag_raw_candidate_structures": deepcopy(raw_candidates),
            "scientific_approval": False,
        },
        "diagnostics": deepcopy(dag_result.get("diagnostics") or []),
    }

