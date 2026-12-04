"""Bilingual Owner choices for science/resource decisions; engineering stays agent-owned."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
import json
import re
from typing import Any

_INTERNAL_PATH_TERMS = (
    "owner_authorizer", "integration_factory", "factory_path", "factory_signature",
    "cli_arg", "cli_flag", "json_schema", "schema_validation", "branch_name",
    "git_branch", "target_split", "multi_target_split", "single_multi_target",
    "software_version", "runtime_version", "binary_path", "executable_path",
    "capability_route", "api_signature",
)
_INTERNAL_TEXT_PATTERNS = (
    re.compile(r"\bowner[_ -]authorizer\b", re.I),
    re.compile(r"\bintegration factory\b|\bfactory path\b|\bfactory signature\b", re.I),
    re.compile(r"\bcli (?:argument|flag|parameter|option)\b", re.I),
    re.compile(r"\bjson schema\b|\bschema validation\b|\bpaste (?:the )?json\b", re.I),
    re.compile(r"\b(?:git )?branch(?: name| strategy)?\b", re.I),
    re.compile(r"\b(?:single|multi)[ -]target (?:split|splitting|partition)\b", re.I),
    re.compile(r"\btarget[- ]scoped executor wiring\b", re.I),
)
_RESOURCE_LABELS = {
    "nodes": "计算节点数量", "mpi_ranks": "MPI 并行进程数",
    "openmp_threads": "每进程线程数", "gpu_count": "GPU 数量",
    "memory_gb": "内存容量", "walltime_seconds": "作业最长运行时长",
    "scratch_gb": "临时高速存储空间",
}
_GUIDANCE = {
    "model_type": ("模型类型", "决定用哪一种物理/化学对象表示来回答研究问题", "模型假设会改变结果所代表的物理对象；应优先满足研究问题与原文定义", "模型复杂度和自由度增加通常会增加计算量，实际耗时取决于体系规模与算法"),
    "scientific_role": ("模型的科学角色", "说明结构代表初始构型、吸附中间体、催化位点还是其他研究对象", "角色决定结构与后续能量/反应路径的解释方式；选错会破坏与研究问题的对应关系", "更复杂模型可能增加成本；不应为节省时间改变模型科学含义"),
    "model_family": ("模型类别", "决定采用分子、周期材料、有限团簇等哪类物理模型", "不同类别代表不同边界条件与物理假设，不能只按数值精度高低互换", "模型类别和边界条件不同，资源需求也不同，必须按实际模型评估"),
    "scientific_role": ("模型的科学角色", "说明结构代表初始构型、吸附中间体、催化位点还是其他研究对象", "角色决定结构与后续能量/反应路径的解释方式；选错会破坏与研究问题的对应关系", "更复杂模型可能增加成本；不应为节省时间改变模型科学含义"),
    "xc_functional": ("交换-相关泛函", "决定电子相互作用的近似描述，影响能量、键合与反应趋势", "不同泛函可能改变吸附能、反应能垒和几何结构；更复杂不等于必然更准确", "较昂贵泛函可能增加单步耗时；核时变化依赖软件实现和体系规模"),
    "dispersion": ("色散相互作用处理", "决定是否以及如何描述长程范德华作用", "对吸附、层间作用和弱相互作用体系可能直接影响结构与能量", "通常带来一定额外开销，量级需由方法和体系验证"),
    "basis_set": ("基组", "决定电子波函数可用的数学表示空间", "更完备基组有助于降低基组误差，但必须结合收敛测试判断是否足够", "更大的基组通常提高内存和计算开销，可能增加总核时"),
    "pseudopotential": ("赝势/芯电子处理", "决定芯电子如何近似处理以及价电子的有效相互作用", "必须与元素、泛函和基组兼容；不匹配会造成系统性误差", "不同赝势的成本差别依赖实现，不能仅凭名称推断核时"),
    "cutoff_ry": ("截断能", "控制数值表示的空间分辨率", "提高截断能通常减小离散误差；最终值应由收敛测试决定", "提高截断能一般增加计算量和核时，需要用收敛曲线权衡"),
    "rel_cutoff_ry": ("相对截断参数", "控制多重网格上的数值精度", "影响数值积分/网格误差，需与截断能共同做收敛性判断", "设置更严格通常增加计算量；无基准时不提供小时或核时数字"),
    "charge": ("体系总电荷", "决定电子总数，是体系电子态的基本科学条件", "会改变电子占据、键合和反应机理，必须来自化学计量或明确判断", "电子数变化可能影响 SCF 难度和成本，不能当作普通性能旋钮"),
    "multiplicity": ("自旋多重度", "确定总自旋态及未成对电子数", "错误自旋态可能改变基态、磁性与反应能量", "不同自旋态的收敛难度和耗时可能不同，不能无依据选择最省时者"),
    "spin": ("自旋状态", "描述体系的总自旋/自旋极化情况", "直接影响电子态、磁矩和化学解释，应由电子结构证据决定", "自旋极化计算可能增加计算负担，实际核时依赖体系与收敛行为"),
    "uks": ("非限制自旋计算", "决定自旋上、下电子密度是否允许分别优化", "对开壳层或磁性体系可能是必要条件；错误设置可能约束到错误电子态", "额外自旋自由度可能增加开销，需以体系物理性质为依据"),
    "periodicity": ("周期性边界条件", "决定体系按孤立分子/团簇还是周期性材料处理", "边界条件改变模型物理含义，不能只根据计算方便程度选择", "周期方向与晶胞大小决定计算规模；改变边界条件会改变核时结构"),
    "kpoints": ("布里渊区采样", "决定周期体系在倒空间中的采样密度", "更密采样通常降低积分误差，应通过能量/性质收敛测试确定", "采样点增加会增加计算工作量和总核时"),
    "smearing": ("电子占据展宽方法", "处理金属或小带隙体系的电子占据与数值收敛", "会影响电子占据及部分能量，选择需匹配体系电子性质", "可能改变 SCF 迭代次数和耗时，无法脱离体系给出固定核时"),
    "poisson_solver": ("静电势求解方式", "决定电荷密度对应的静电边界求解方法", "必须与孤立/周期边界和模型几何相匹配", "不同求解器的成本取决于几何和实现"),
    "solvation": ("溶剂环境模型", "决定是否描述隐式溶剂或显式溶剂分子", "可能影响电荷分布、吸附能和反应路径，需匹配研究条件", "显式溶剂通常扩大体系；隐式模型也可能带来数值开销"),
    "resource_profile": ("算力配置方案", "决定计算任务使用的节点、并行度、内存、运行时长和临时存储", "资源配置不能替代科学方法；配置不足可能导致作业失败，过量申请也不会自动提高精度", "更多节点不保证按比例缩短时间；核时随节点数、并行效率和占用时长变化"),
}

def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""

def _leaf(path: str) -> str:
    return re.split(r"[./\[\]]", path.strip())[-1].casefold()

def is_internal_engineering_requirement(field_path: Any, source: Any = None) -> bool:
    """Identify CLI/schema/wiring questions that must never be escalated to the Owner."""
    path = _text(field_path).casefold()
    normalized = re.sub(r"[^a-z0-9_]+", "_", path)
    if any(term in normalized for term in _INTERNAL_PATH_TERMS):
        return True
    if _leaf(path) in {"schema", "cli", "integration", "signature", "factory"}:
        return True
    if isinstance(source, Mapping):
        raw = " ".join(_text(source.get(key)) for key in (
            "code", "message", "reason", "question", "recommended_action", "value_contract"
        ))
    else:
        raw = _text(source)
    return any(pattern.search(raw) for pattern in _INTERNAL_TEXT_PATTERNS)

def _guidance(field_path: str) -> tuple[str, str, str, str]:
    leaf = _leaf(field_path)
    if field_path in _GUIDANCE:
        return _GUIDANCE[field_path]
    if leaf in _GUIDANCE:
        return _GUIDANCE[leaf]
    if leaf in _RESOURCE_LABELS:
        return (
            _RESOURCE_LABELS[leaf], "决定计算作业可使用的资源配额与运行环境",
            "资源数量本身不提高科学精度；应满足经验证的任务需求和集群规则",
            "更多资源可能提高并行度，也可能因扩展效率不足而增加总核时",
        )
    label = "待确认的科学参数"
    return (
        label, "这是决定计算模型或研究方法能否正确回答科学问题的一项输入",
        "影响取决于具体体系和候选值；必须依据 Word 原文、证据或可复核候选项判断",
        "目前没有足够依据量化耗时或核时；系统不会编造性能数字",
    )

def _value_label(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return str(value)

def _source_clue(ref: Any) -> str | None:
    if not isinstance(ref, Mapping):
        return None
    locator = ref.get("locator") if isinstance(ref.get("locator"), Mapping) else {}
    title = ref.get("title") or ref.get("document_title") or ref.get("source_name") or ref.get("label")
    parts = [str(title)] if title else []
    for key, label in (("page", "页"), ("paragraph", "段"), ("section", "节"), ("table", "表"), ("figure", "图")):
        value = locator.get(key, ref.get(key))
        if value is not None and str(value).strip():
            parts.append(f"第{value}{label}" if key in {"page", "paragraph"} else f"{value}{label}")
    if not parts:
        kind = _text(ref.get("source_kind") or ref.get("source_type"))
        if kind:
            parts.append({"MANIFEST": "已确认的 Word/Manifest 证据", "PROJECT_PROFILE": "已登记项目配置"}.get(kind, kind))
    return " / ".join(parts)[:160] or None

def _source_clues(source: Mapping[str, Any], options: Sequence[Any]) -> list[str]:
    clues: list[str] = []
    for key in ("word_clues", "source_clues"):
        raw = source.get(key)
        if isinstance(raw, str) and raw.strip():
            clues.append(raw.strip()[:200])
        elif isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            clues.extend(str(item).strip()[:200] for item in raw if isinstance(item, str) and item.strip())
    single_ref = _text(source.get("source_ref"))
    if single_ref:
        clues.append(single_ref[:200])
    refs = source.get("source_refs")
    refs = list(refs) if isinstance(refs, Sequence) and not isinstance(refs, (str, bytes)) else []
    for option in options:
        if isinstance(option, Mapping):
            option_refs = option.get("source_refs")
            if isinstance(option_refs, Sequence) and not isinstance(option_refs, (str, bytes)):
                refs.extend(option_refs)
    for ref in refs:
        clue = _source_clue(ref)
        if clue and clue not in clues:
            clues.append(clue)
    return clues[:8]

def build_owner_facing_question(
    field_path: str, blocker_kind: str, source: Mapping[str, Any] | None = None,
    options: Sequence[Any] = (),
) -> dict[str, Any]:
    """Return bilingual natural-language options; values only come from supplied evidence."""
    source = source if isinstance(source, Mapping) else {}
    if is_internal_engineering_requirement(field_path, source):
        return {
            "audience": "EXECUTION_AGENT", "decision_class": "INTERNAL_ENGINEERING",
            "decision_required": False, "question_zh": "", "question_en": "",
            "options": [], "recommended_option_id": None,
        }
    label, meaning, accuracy, runtime = _guidance(field_path)
    all_raw_options = [item for item in options if isinstance(item, Mapping)]
    additional_candidates = max(0, len(all_raw_options) - 2)
    raw_options = all_raw_options[:2] if len(all_raw_options) <= 2 else all_raw_options[:1]
    rendered: list[dict[str, Any]] = []
    for index, item in enumerate(raw_options):
        value = item.get("value")
        if value is None:
            value = next((item.get(key) for key in ("selected_value", "decision_value", "profile", "allocation") if item.get(key) is not None), None)
        source_id = item.get("option_id") or item.get("id")
        rendered.append({
            "option_id": chr(ord("A") + index),
            "label_zh": _text(item.get("label_zh") or item.get("label") or item.get("name")) or (
                f"采用来源候选值：{_value_label(value)}" if value is not None else "采用该来源候选方案"
            ),
            "label_en": _text(item.get("label_en") or item.get("label") or item.get("name")) or (
                f"Use source-backed candidate: {_value_label(value)}" if value is not None else "Use this source-backed candidate"
            ),
            "value": deepcopy(value), "resolvable": value is not None,
            "source_option_id": source_id, "source_refs": deepcopy(item.get("source_refs") or []),
            "scientific_basis": _text(item.get("rationale") or item.get("description") or item.get("basis")),
            "accuracy_impact": _text(item.get("accuracy_impact")) or accuracy,
            "runtime_impact": _text(item.get("runtime_impact")) or runtime,
            "core_hour_impact": _text(item.get("core_hour_impact")) or
                "核时取决于实际节点数、并行效率和运行时长；没有匹配基准时不提供数值估算。",
            "recommended": item.get("recommended") is True,
        })
    if len(all_raw_options) > 2:
        rendered.append({
            "option_id": "B",
            "label_zh": f"让执行端继续展示并比较其余 {len(all_raw_options) - 1} 个来源候选",
            "label_en": "Ask the execution agent to present and compare the remaining source-backed candidates",
            "value": None, "resolvable": False, "source_option_id": None, "source_refs": [],
            "scientific_basis": "不能静默舍弃额外来源候选；执行端应整理完整候选及其适用性后再询问",
            "accuracy_impact": accuracy,
            "runtime_impact": runtime,
            "core_hour_impact": "候选整理不启动正式计算；核时需要候选方案和匹配资源基准",
            "recommended": False,
        })
    elif len(all_raw_options) == 1:
        rendered.append({
            "option_id": "B",
            "label_zh": "让执行端继续查找其他来源可靠且适配当前体系的候选方案",
            "label_en": "Ask the execution agent to find other source-backed candidates compatible with this system",
            "value": None, "resolvable": False, "source_option_id": None, "source_refs": [],
            "scientific_basis": "继续检索不会将未核实的配置变成默认值",
            "accuracy_impact": accuracy,
            "runtime_impact": "候选检索阶段不启动正式计算；运行成本待候选确认后评估",
            "core_hour_impact": "候选检索不占正式计算核时；实际核时待选定方案和基准验证",
            "recommended": False,
        })
    if not rendered:
        rendered.extend([
            {
                "option_id": "A", "label_zh": "先从 Word 原文或已批准项目配置中核对原值，再按原值回填",
                "label_en": "Recover the exact value from the Word source or an approved project profile",
                "value": None, "resolvable": False, "source_option_id": None, "source_refs": [],
                "scientific_basis": "仅使用可追溯的原文/批准配置，不采用猜测值",
                "accuracy_impact": "保留原方案科学设定；若原文没有明确值则不能据此补值",
                "runtime_impact": "执行端确认参数后再评估耗时；当前不启动计算",
                "core_hour_impact": "参数未落实前不产生计算核时", "recommended": False,
            },
            {
                "option_id": "B", "label_zh": "先由系统枚举并比较有证据支持的候选方案，再由 Owner 选择",
                "label_en": "Have the system enumerate evidence-backed candidates for an Owner choice",
                "value": None, "resolvable": False, "source_option_id": None, "source_refs": [],
                "scientific_basis": "候选项必须附带文献/项目证据和适用条件",
                "accuracy_impact": "可比较候选方法的适用性与精度证据；无证据时不宣称某项更准确",
                "runtime_impact": "候选比较阶段不启动正式计算；选定后再评估运行成本",
                "core_hour_impact": "候选比较不占正式计算核时；实际核时待选定方案和基准验证",
                "recommended": False,
            },
        ])
    rendered.append({
        "option_id": chr(ord("A") + len(rendered)),
        "label_zh": "暂缓这项决定，保持阻塞，不启动依赖该参数的计算",
        "label_en": "Defer this decision; keep the run blocked and do not launch dependent calculations",
        "value": None, "resolvable": False, "source_option_id": None, "source_refs": [],
        "scientific_basis": "缺少可核实参数时，暂缓比擅自补值更可靠",
        "accuracy_impact": "避免因臆测参数造成不可解释或不可复现的科学结果",
        "runtime_impact": "计算启动延后；不会因为未决参数消耗作业时间",
        "core_hour_impact": "本选项不产生新的计算核时", "recommended": False,
    })
    recommended = next((item["option_id"] for item in rendered if item["recommended"]), rendered[-1]["option_id"])
    clue_list = _source_clues(source, all_raw_options)
    word_clue = "；".join(clue_list) if clue_list else (
        "当前已登记材料中尚未定位到可核实的明确原值；执行端应继续查阅 Word 与项目证据，不得猜测。"
    )
    extra = f"另有 {additional_candidates} 个候选，执行端会继续整理，不会静默丢弃。" if additional_candidates else ""
    zh = f"需要确认“{label}”。它的科学/算力意义是：{meaning}。Word 原文线索：{word_clue}。{extra}请在下方选择 A/B/C；可直接回复“1A, 2B”。"
    en = f"Please confirm {label}. Its scientific/resource meaning is: {meaning}. Word-source clues: {word_clue}. Choose A/B/C; a compact reply such as “1A, 2B” is accepted."
    return {
        "audience": "OWNER", "decision_class": "COMPUTE_RESOURCES" if _leaf(field_path) in _RESOURCE_LABELS or _leaf(field_path) == "resource_profile" else "SCIENCE",
        "decision_required": True, "question_zh": zh, "question_en": en,
        "physical_meaning_zh": meaning, "physical_meaning_en": meaning,
        "word_source_clue_zh": word_clue, "options": rendered,
        "additional_candidate_count": additional_candidates,
        "recommended_option_id": recommended,
        "recommendation_reason_zh": (
            "沿用来源明确标记的推荐项；仍须保留审批与 Freeze 门禁。"
            if recommended != rendered[-1]["option_id"]
            else "没有来源明确标记的推荐候选，因此推荐暂缓，直至出现可核实的科学值/资源配置。"
        ),
        "accuracy_context_zh": accuracy, "runtime_context_zh": runtime,
        "answer_format": "可只回复选项编号，例如 1A, 2B；系统按 question_id 将所选来源值映射回对应字段，不要求 Owner 提供 JSON。",
        "formal_authorization_required": blocker_kind == "FORMAL_OWNER_DECISION_OR_AUTHORIZATION_REQUIRED",
    }

def build_method_owner_questions(
    fields: Mapping[str, Any], missing_fields: Sequence[str],
    proposed_fields: Sequence[str], conflicting_fields: Sequence[str],
) -> list[dict[str, Any]]:
    questions = []
    for path in dict.fromkeys([*missing_fields, *proposed_fields, *conflicting_fields]):
        if is_internal_engineering_requirement(path):
            continue
        record = fields.get(path, {})
        record = record if isinstance(record, Mapping) else {}
        options = record.get("candidates") or record.get("conflicting_sources") or []
        options = options if isinstance(options, Sequence) else []
        display = build_owner_facing_question(path, "METHOD_PLAN_FIELD", record, options)
        if display.get("decision_required"):
            questions.append({"field_path": path, "status": record.get("status", "MISSING"), "owner_facing": display})
    return questions

def build_resource_owner_questions(
    *, engine: str, task_type: str, structure: Mapping[str, Any],
    missing_profile_fields: Sequence[str], profile_candidates: Sequence[Any] = (),
) -> list[dict[str, Any]]:
    if not missing_profile_fields:
        return []
    candidates = []
    for item in profile_candidates:
        if not isinstance(item, Mapping) or item.get("verified") is not True or not _text(item.get("source_ref")):
            continue
        if str(item.get("engine", "")).casefold() != engine.casefold() or str(item.get("task_type", "")).casefold() != task_type.casefold():
            continue
        allocation = item.get("allocation")
        if not isinstance(allocation, Mapping) or any(allocation.get(key) is None for key in _RESOURCE_LABELS):
            continue
        candidates.append({
            "option_id": item.get("profile_id") or item.get("name"),
            "label": _text(item.get("label") or item.get("profile_id") or item.get("name")) or "已验证资源配置",
            "value": {"profile_id": item.get("profile_id"), "engine": engine, "task_type": task_type,
                      "allocation": deepcopy(dict(allocation)), "source_ref": item.get("source_ref"), "verified": True},
            "rationale": _text(item.get("rationale")) or "与当前计算引擎/任务类型匹配，且包含可追溯来源。",
            "source_refs": [{"source_kind": "RESOURCE_PROFILE", "source_name": item.get("profile_id") or item.get("name")}],
            "recommended": item.get("recommended") is True,
        })
    missing_labels = [_RESOURCE_LABELS.get(str(path), str(path)) for path in missing_profile_fields]
    source = {
        "message": "当前缺少完整、可验证且与当前引擎和任务类型匹配的算力配置。",
        "source_clues": ["Word 原文中的计算规模/资源要求是需求线索；实际分配必须来自已验证的集群配置。"],
    }
    display = build_owner_facing_question("resource_profile", "RESOURCE_PROFILE_MISSING", source, candidates)
    display["resource_fields_missing_zh"] = missing_labels
    display["resource_context_zh"] = (
        f"当前体系约 {structure.get('atom_count') or '未知'} 个原子，计算类型为 "
        f"{structure.get('system_type') or '未明确'}；实际分配只接受与引擎和任务匹配的已验证配置。"
    )
    return [{"field_path": "resource_profile", "status": "MISSING", "owner_facing": display}]

def build_input_generation_tier_question(tier_result: Mapping[str, Any]) -> dict[str, Any]:
    """Render Fast/Balanced/High-Accuracy proposals as a natural-language A/B/C choice."""
    tiers = tier_result.get("tiers")
    if not isinstance(tiers, Mapping) or not all(name in tiers for name in ("Fast", "Balanced", "High-Accuracy")):
        raise ValueError("all three source-derived input-generation tiers are required")
    system = tier_result.get("system") if isinstance(tier_result.get("system"), Mapping) else {}
    size = system.get("atom_count", "未知")
    elements = system.get("elements") or []
    boundary = system.get("boundary_conditions", "未明确")
    clues = tier_result.get("word_source_clues") or tier_result.get("source_refs") or []
    clue_text = "；".join(str(item) for item in clues) if isinstance(clues, Sequence) and not isinstance(clues, (str, bytes)) else _text(clues)
    clue_text = clue_text or "参数基线来自当前冻结 CalculationPlan；请沿 Planning Bundle 的证据引用核对 Word 原文。"
    labels = {
        "Fast": ("快速探索档", "较低数值精度与较宽松 SCF/几何优化收敛"),
        "Balanced": ("平衡档", "保持冻结 Plan 基准；适合常规正式计算"),
        "High-Accuracy": ("高精度档", "提高网格精度并收紧收敛；最终仍需收敛验证"),
    }
    options = []
    for option_id, name in zip(("A", "B", "C"), ("Fast", "Balanced", "High-Accuracy")):
        item = tiers[name]
        runtime = item.get("estimated_runtime") if isinstance(item.get("estimated_runtime"), Mapping) else {}
        tradeoff = _text(item.get("tradeoff")) or labels[name][1]
        relative = _text(runtime.get("relative_to_balanced")) or "相对耗时未知"
        absolute = _text(runtime.get("absolute_estimate")) or "无可靠绝对耗时估算"
        basis = _text(runtime.get("basis")) or "需由同类计算实测验证"
        options.append({
            "option_id": option_id,
            "label_zh": f"{name}（{labels[name][0]}）",
            "label_en": name,
            "value": {"tier": name, **deepcopy(dict(item))},
            "resolvable": True,
            "source_refs": deepcopy(tier_result.get("source_refs") or []),
            "scientific_basis": tradeoff,
            "accuracy_impact": labels[name][1],
            "runtime_impact": f"{relative}；{absolute}；{basis}",
            "core_hour_impact": "核时 = 实际占用核数 × 运行时间。当前没有同类历史基准及已确认资源配置，不提供伪精确核时数值。",
            "recommended": item.get("recommended") is True,
            "unresolved_fields": deepcopy(item.get("unresolved_fields") or []),
        })
    recommendation = next((item["option_id"] for item in options if item["recommended"]), "B")
    return {
        "audience": "OWNER",
        "decision_class": "COMPUTE_RESOURCES",
        "decision_required": True,
        "question_zh": (
            f"当前冻结方案的输入参数可按三档生成：体系约 {size} 个原子，元素 {', '.join(map(str, elements)) or '未提供'}，"
            f"边界条件 {boundary}。Word/方案来源线索：{clue_text}。请按精度与耗时权衡选择 A/B/C，可直接回复“1A”。"
        ),
        "question_en": (
            f"Select an input-generation tier for the frozen baseline ({size} atoms; boundary {boundary}). "
            f"Source clue: {clue_text}. Choose A/B/C; a compact reply such as “1B” is accepted."
        ),
        "physical_meaning_zh": "三档只调整输入数值精度与 SCF/几何优化收敛严格度，不改变冻结 CalculationPlan 的科学模型定义；修改后的输入仍需按正式流程重新科学复核。",
        "word_source_clue_zh": clue_text,
        "options": options,
        "recommended_option_id": recommendation,
        "recommendation_reason_zh": "沿用 tier proposal 明确标记的推荐档位；当前契约中的 Balanced 为默认推荐，但不会自动选择或执行。",
        "accuracy_context_zh": "Fast 适合先行探索；Balanced 保留冻结基准；High-Accuracy 使用更严格参数，仍需实际收敛验证。",
        "runtime_context_zh": "仅展示 tier proposal 提供的相对成本趋势；无同类运行基准时不声称具体墙钟时间。",
        "answer_format": "可只回复选项编号，例如 1A；系统按 question_id 将选择映射为该档完整参数对象，不要求 Owner 粘贴 JSON。",
        "formal_authorization_required": False,
        "calculation_plan_sha256_unchanged": True,
        "freeze_or_submission_authorized": False,
    }

def parse_compact_owner_choices(questions: Sequence[Mapping[str, Any]], response: str) -> dict[str, Any]:
    """Map compact choices such as 1A, 2B to source values; never grant approval."""
    if not isinstance(response, str) or not response.strip():
        raise ValueError("a compact Owner choice response is required")
    matches = list(re.finditer(r"(?:(\d+)\s*)?([A-Z])", response, re.I))
    residue = re.sub(r"(?:(?:\d+)\s*)?[A-Z]", "", response, flags=re.I)
    residue = re.sub(r"[\s,，;；、/]+", "", residue)
    if not matches or residue or any(match.group(2).upper() not in {"A", "B", "C"} for match in matches):
        raise ValueError("use displayed A/B/C choices such as 1A, 2B")
    if any(match.group(1) is None for match in matches) and len(matches) != 1:
        raise ValueError("number each choice when answering more than one question")
    answers, unresolved, used = [], [], set()
    for match in matches:
        index = int(match.group(1)) if match.group(1) else 1
        if index < 1 or index > len(questions) or index in used:
            raise ValueError(f"question number {index} is missing, repeated, or out of range")
        used.add(index)
        question = questions[index - 1]
        display = question.get("owner_facing")
        if not isinstance(display, Mapping) or display.get("decision_required") is not True:
            raise ValueError(f"question {index} is not an Owner decision question")
        option_id = match.group(2).upper()
        option = next((item for item in display.get("options", []) if isinstance(item, Mapping) and item.get("option_id") == option_id), None)
        if option is None:
            raise ValueError(f"option {option_id} is not available for question {index}")
        item = {
            "question_number": index, "question_id": question.get("question_id"),
            "field_path": question.get("field_path"), "option_id": option_id,
            "formal_authorization_required": bool(display.get("formal_authorization_required")),
        }
        if option.get("resolvable") is True:
            item["value"] = deepcopy(option.get("value"))
            item["source_refs"] = deepcopy(option.get("source_refs") or [])
            answers.append(item)
        else:
            item["follow_up_required"] = True
            item["reason"] = "该选项是查证/暂缓指令，不含具体科学或资源值；执行端须完成查证后再回填。"
            unresolved.append(item)
    return {
        "status": "RESOLVED" if not unresolved else "NEEDS_FOLLOW_UP",
        "answers": answers, "unresolved_choices": unresolved,
        "all_choices_accounted_for": len(used) == len(questions),
        "authorization_granted": False, "freeze_granted": False, "submission_authorized": False,
    }

__all__ = [
    "build_owner_facing_question", "build_method_owner_questions",
    "build_resource_owner_questions", "build_input_generation_tier_question",
    "is_internal_engineering_requirement",
    "parse_compact_owner_choices",
]
