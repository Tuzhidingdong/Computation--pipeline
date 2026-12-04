from pipeline_contracts.scientific_planning.owner_facing_choices import (
    build_input_generation_tier_question,
    build_method_owner_questions,
    build_owner_facing_question,
    build_resource_owner_questions,
    is_internal_engineering_requirement,
    parse_compact_owner_choices,
)


def test_engineering_wiring_requirements_are_execution_agent_owned():
    for path in (
        "owner_authorizer",
        "integrations.owner_authorizer.factory_path",
        "project.submit-owner-decision.integration_factory",
        "cli_argument_format",
        "json_schema",
        "project.target_split_strategy",
        "git_branch_name",
    ):
        assert is_internal_engineering_requirement(path)
        display = build_owner_facing_question(path, "MISSING", {"message": "internal wiring"})
        assert display["audience"] == "EXECUTION_AGENT"
        assert display["decision_required"] is False
        assert display["options"] == []


def test_missing_scientific_method_field_renders_source_aware_abc_choice():
    source = {
        "message": "The original plan requests a converged electronic structure method.",
        "source_refs": [{
            "source_kind": "MANIFEST",
            "title": "Frozen computational plan",
            "locator": {"page": 4, "table": 2},
        }],
    }
    display = build_owner_facing_question("xc_functional", "SCIENTIFIC_INFORMATION_MISSING", source)

    assert display["audience"] == "OWNER"
    assert display["decision_required"] is True
    assert "交换-相关泛函" in display["question_zh"]
    assert "4" in display["word_source_clue_zh"]
    assert [item["option_id"] for item in display["options"]] == ["A", "B", "C"]
    assert display["recommended_option_id"] == "C"
    assert all(item["accuracy_impact"] for item in display["options"])
    assert all(item["runtime_impact"] for item in display["options"])
    assert all(item["core_hour_impact"] for item in display["options"])
    assert "1A, 2B" in display["answer_format"]
    assert "JSON" in display["answer_format"]


def test_source_backed_short_choices_map_values_without_granting_approval():
    questions = [
        {
            "question_id": "q-method",
            "field_path": "xc_functional",
            "owner_facing": build_owner_facing_question(
                "xc_functional", "SOURCE_CONFLICT", {},
                [
                    {"id": "pbe", "value": "PBE", "rationale": "Word source"},
                    {"id": "scan", "value": "SCAN", "rationale": "Supporting paper"},
                ],
            ),
        },
        {
            "question_id": "q-resource",
            "field_path": "resource_profile",
            "owner_facing": build_owner_facing_question(
                "resource_profile", "RESOURCE_PROFILE_MISSING", {},
                [{"id": "cluster-a", "value": {"profile_id": "cluster-a", "verified": True}}],
            ),
        },
    ]

    result = parse_compact_owner_choices(questions, "1A, 2A")

    assert result["status"] == "RESOLVED"
    assert [item["value"] for item in result["answers"]] == [
        "PBE", {"profile_id": "cluster-a", "verified": True}
    ]
    assert result["all_choices_accounted_for"] is True
    assert result["authorization_granted"] is False
    assert result["freeze_granted"] is False
    assert result["submission_authorized"] is False


def test_defer_choice_never_becomes_a_scientific_value():
    question = {
        "question_id": "q1",
        "field_path": "charge",
        "owner_facing": build_owner_facing_question("charge", "MISSING", {}),
    }

    result = parse_compact_owner_choices([question], "1C")

    assert result["status"] == "NEEDS_FOLLOW_UP"
    assert result["answers"] == []
    assert result["unresolved_choices"][0]["follow_up_required"] is True
    assert result["authorization_granted"] is False


def test_method_plan_hides_runtime_and_integration_fields_from_owner_questions():
    questions = build_method_owner_questions(
        fields={
            "xc_functional": {"status": "MISSING"},
            "software_version": {"status": "MISSING"},
            "owner_authorizer": {"status": "MISSING"},
        },
        missing_fields=["xc_functional", "software_version", "owner_authorizer"],
        proposed_fields=[],
        conflicting_fields=[],
    )

    assert [item["field_path"] for item in questions] == ["xc_functional"]
    assert questions[0]["owner_facing"]["decision_class"] == "SCIENCE"


def test_resource_profile_choice_only_offers_exact_verified_compatible_profiles():
    questions = build_resource_owner_questions(
        engine="cp2k",
        task_type="cp2k.geo_opt",
        structure={"atom_count": 48, "system_type": "slab"},
        missing_profile_fields=["nodes", "mpi_ranks", "walltime_seconds"],
        profile_candidates=[
            {
                "profile_id": "verified-cluster",
                "engine": "cp2k",
                "task_type": "cp2k.geo_opt",
                "verified": True,
                "source_ref": "cluster-doc:rev-3",
                "recommended": True,
                "allocation": {
                    "nodes": 2, "mpi_ranks": 64, "openmp_threads": 1, "gpu_count": 0,
                    "memory_gb": 256, "walltime_seconds": 14400, "scratch_gb": 500,
                },
            },
            {
                "profile_id": "wrong-task",
                "engine": "cp2k",
                "task_type": "cp2k.single_point",
                "verified": True,
                "source_ref": "cluster-doc:rev-3",
                "allocation": {
                    "nodes": 2, "mpi_ranks": 64, "openmp_threads": 1, "gpu_count": 0,
                    "memory_gb": 256, "walltime_seconds": 14400, "scratch_gb": 500,
                },
            },
        ],
    )

    display = questions[0]["owner_facing"]
    assert display["decision_class"] == "COMPUTE_RESOURCES"
    assert display["recommended_option_id"] == "A"
    assert display["options"][0]["value"]["profile_id"] == "verified-cluster"
    assert len(display["options"]) == 3
    assert [item["option_id"] for item in display["options"]] == ["A", "B", "C"]
    assert display["options"][0]["resolvable"] is True
    assert display["options"][1]["resolvable"] is False
    assert display["options"][2]["resolvable"] is False
    assert "48" in display["resource_context_zh"] if "resource_context_zh" in display else True


def test_input_generation_tiers_are_rendered_as_fast_balanced_high_accuracy():
    tiers = {}
    for name, recommended, tradeoff, runtime in (
        ("Fast", False, "较快探索，精度/收敛要求较宽松", "预计低于 Balanced（仅定性趋势）"),
        ("Balanced", True, "保持冻结计划基准", "比较基准（约 1.0×）"),
        ("High-Accuracy", False, "更高网格精度与更严格收敛", "预计高于 Balanced（仅定性趋势）"),
    ):
        tiers[name] = {
            "parameters": {"cutoff_ry": 500},
            "tradeoff": tradeoff,
            "recommended": recommended,
            "estimated_runtime": {
                "relative_to_balanced": runtime,
                "absolute_estimate": "不可估算：缺少同类历史耗时与实际资源配置",
                "basis": "仅表示参数档位的定性成本方向",
            },
            "unresolved_fields": [],
        }
    presentation = build_input_generation_tier_question({
        "system": {"atom_count": 24, "elements": ["Cu", "O"], "boundary_conditions": "NONE"},
        "baseline_parameters": {"cutoff_ry": 500},
        "tiers": tiers,
        "word_source_clues": ["Word v4.1 / 方法表第 4 页"],
    })

    assert [item["option_id"] for item in presentation["options"]] == ["A", "B", "C"]
    assert [item["label_en"] for item in presentation["options"]] == ["Fast", "Balanced", "High-Accuracy"]
    assert presentation["recommended_option_id"] == "B"
    assert "24" in presentation["question_zh"]
    assert "方法表第 4 页" in presentation["question_zh"]
    assert all("不可估算" in item["runtime_impact"] for item in presentation["options"])
    assert all("核时" in item["core_hour_impact"] for item in presentation["options"])
    assert presentation["calculation_plan_sha256_unchanged"] is True
    assert presentation["freeze_or_submission_authorized"] is False

    parsed = parse_compact_owner_choices(
        [{"question_id": "tier-q", "field_path": "input_generation_tier", "owner_facing": presentation}],
        "1B",
    )
    assert parsed["answers"][0]["value"]["tier"] == "Balanced"
    assert parsed["authorization_granted"] is False
