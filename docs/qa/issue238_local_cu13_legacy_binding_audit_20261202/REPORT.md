# Issue #238 — Local read-only audit: #206 Validator receipt digest + legacy Cu13 binding receipt

**结论：两项均已完成，历史文件未改动。**
- **A（Validator receipt digest）PASS**：用 PR #224 importer 的精确规范化重算后，`output_report_sha256 = de6c4c22…`、canonical `report_id = validation-report-3d03713b…`。**#232 的 REPORT.md 值正确；#232 的 evidence.json 值 `e6a8e7a0…` 错误**（它来自一个手工 5 字段子集，而非 importer 的完整 body）。根因已定位到 receipt 内一个“整数键映射”导致的 JSON 规范化不稳定，而非文件损坏。
- **B（legacy candidate/selection receipt）PASS（有限范围）**：`c332776b…` 是 receipt 内容地址（canonical `receipt_sha256`），不是文件 SHA。该 receipt 足以按哈希绑定 Run / target / candidate ID / CandidateSet / Manifest / Inventory / Selection；但它**不携带** candidate fingerprint、structure path/SHA、source EvidenceRefs、签名/custody，且其自身声明 **NOT an official Selection**。

执行者：本地 Windows Agent（tester-only，read-only）。未修改源码/配置/依赖，未写历史 #206/#219 Run 或 state DB，未运行 Builder/CP2K/DFT/HPC/SSH/SCP/Slurm，未登记 Artifact，未提交 Owner DecisionRecord，未 push 到 main/integration/任何产品 PR 分支。

---

## 0. 输入与固定版本

| 项 | 值 |
|---|---|
| #206 Validator receipt | SHA-256 `bf076353a5d43851df5e16d2d46e14bf6d408c6830421a00d000da9360c1cffa`（与 Issue #238 pin 一致） |
| PR #224 importer | commit `8c79aa4938147268561959c8bfc2fe4b2817e252` |
| #195 Validator（对照） | PR #195 exact HEAD `7e0f2da27bfd897cfd94bca0a412828166495404`（detached、clean） |
| legacy receipt | `<ISSUE206_DIR>/receipts/candidate_selection_receipt_c332776bb5ab83ad.json` |

---

## A. Validator receipt 的 `report_id` 对账

### A.1 独立重算（按 PR #224 importer 的精确规则）

Importer 规则（`prebuilt_candidate_import.py` @ `8c79aa49`）：
- `output_report_sha256 = canonical_sha256(receipt 去掉 output_report_sha256)`
- `report_id = "validation-report-" + canonical_sha256(receipt 去掉 report_id 与 output_report_sha256)[:24]`

结果：

| 项 | 值 |
|---|---|
| 文件 SHA-256 | `bf076353a5d43851df5e16d2d46e14bf6d408c6830421a00d000da9360c1cffa` ✅ 与 pin 一致 |
| 记录值 `report_id` | `validation-report-06e1ccbcc2769ecf8cc5d758` |
| 记录值 `output_report_sha256` | `1c6a82237cc3c6c98b506a7a424fe294b55712f71d5ab7aafc686587f449107f` |
| **importer 重算 `output_report_sha256`** | **`de6c4c22e7d385bbcb4096c7bffb05c2aab62e43a1b1cc4a527442e74930737c`** |
| **importer 重算 canonical `report_id`** | **`validation-report-3d03713bd967c78666c47f08`** |

记录值与重算值不一致 → 原始 receipt 确实内部不自洽，保持原样，未重写、未重签、未替换。

### A.2 #232 的 REPORT.md vs evidence.json 对账

| 来源 | 值 | 裁定 |
|---|---|---|
| #232 `REPORT.md` | `validation-report-3d03713bd967c78666c47f08` | **正确**（等于 importer 的 canonical `report_id`） |
| #232 `evidence.json` → `expected_report_id_from_identity` | `validation-report-e6a8e7a02beb1903ba618902` | **错误** |

`e6a8e7a0…` 可精确复现：它是对一个手工构造的 5 字段字典做 canonical SHA-256 后取前 24 位，字段为
`{candidate_id, operation_id, project_run_id, validator_id, validator_version}`。
Importer 实际使用的 identity body 是“receipt 去掉 `report_id` 与 `output_report_sha256`”的**完整** body，不是这个 5 字段子集。因此 #232 evidence.json 的该字段是推导口径错误，不是另一套合法哈希。

### A.3 差异根因（已用回放证明）

#195 receipt 的 `checks[9].observed.vertex_degrees` 是一个**整数键**映射（12 个键，1–12）。`canonical_json` 使用 `json.dumps(..., sort_keys=True)`：
- 内存中是 `int` 键 → 按数值排序：`1,2,…,10,11,12`，输出为字符串键 `"1","2",…,"10","11","12"`；
- 从已持久化 JSON 重新解析后键变为 `str` → 按字典序排序：`"1","10","11","12","2",…`。

两者字节序不同，于是同一份数据在“内存对象”和“JSON 往返后”得到不同摘要。实测：

| body | 指纹 |
|---|---|
| 解析文件（`str` 键），去掉 `output_report_sha256` | `de6c4c22e7d385bbcb4096c7bffb05c2aab62e43a1b1cc4a527442e74930737c`（importer 值） |
| 还原内存对象（`int` 键），去掉 `output_report_sha256` | `1c6a82237cc3c6c98b506a7a424fe294b55712f71d5ab7aafc686587f449107f`（**记录值**） |
| 解析文件，去掉 `report_id`+`output_report_sha256` | `validation-report-3d03713bd967c78666c47f08` |
| 还原内存对象，去掉 `report_id`+`output_report_sha256` | `validation-report-06e1ccbcc2769ecf8cc5d758`（**记录值**） |

一致性回放：用 PR #195 exact HEAD 的 Validator 在**新 scratch 目录**重跑同一 #206 请求，得到**逐字节相同**的 receipt（文件 SHA `bf076353…` 再次复现），且仍不自洽。这排除了“文件被损坏/被改写”，确认是 seal 时的键类型问题。

### A.4 与 #195 原始 canonical hash 函数的比较

`#195` 与 `PR #224` 的 `canonical_json` / `canonical_sha256` 代码块逐字相同：

```python
def canonical_json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    )

def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()
```

所以差异**不是哈希函数不同**，而是：
- `#195` 的持久化边界直接写 `canonical_json(report)`，没有先做 JSON 往返归一化，整数键的顺序在写入后不可复现；
- PR #224 `8c79aa49` 在 `_persist` 中先 `json.loads(canonical_json(report))` 归一化，再在持久化边界重签（reseal），从而固定了键类型与顺序。

这正是 PR #224 importer 对 #206 receipt 的 digest gate fail-closed 的原因；receipt 不应也不需要被修复，修复属于实现侧（已由 `8c79aa49` 完成）。

**A 项裁定：PASS**（对账完成；原始 receipt 保持内部不自洽，属既有 blocker，不在本任务修复范围）。

---

## B. legacy Candidate/Selection receipt 审计

### B.1 文件与内容地址

| 项 | 值 |
|---|---|
| 文件 SHA-256 | `757e5df9b0cee443225fba3cc28e5f047e2f038fac43efd8bc5e73710acb1cea` |
| canonical `receipt_sha256`（去 `receipt_sha256` 后重算） | `c332776bb5ab83ad8ff2fec987a31b5376d327d4a4ff2b527da166e20ac0df08` |
| receipt 内声明的 `receipt_sha256` | `c332776bb5ab83ad8ff2fec987a31b5376d327d4a4ff2b527da166e20ac0df08` |
| 内容地址自洽 | ✅（`c332776b…` 是内容 SHA，不是文件 SHA） |

### B.2 schema / status / 身份字段

| 项 | 值 |
|---|---|
| `schema_version` | `local-qa-candidate-selection-receipt/1.0.0` |
| `status` | `FOR_REVIEW_ONLY` |
| `classification` | `LOCAL_EXECUTION_BINDING` |
| `created_at` | `2026-12-01T09:26:22.182074+00:00` |
| `selected_candidate_id` | `finite-cluster-acbde1b1ec16076e3221` |
| `candidate_set_id` | `finite-cluster-set-4861501e1718c42d3adc` |
| `candidate_set_sha256` | `4861501e1718c42d3adc94991ceeea54a6276fb15a49e5cf8b5f917869301be6` |

### B.3 哈希绑定与独立复核

| 绑定 | receipt 值 | 独立复核 | 结果 |
|---|---|---|---|
| producer Run | `project-df70061a019647ea` | 与 #206 Run 记录一致 | ✅ |
| target | `target-cluster-321ffd8734` | 与 Inventory/Selection 的 selected target 一致 | ✅ |
| Manifest | `manifest@5260448de0f09955` / `5260448de0f09955e5621bfa15e46c2674ed10f4418db9111f2fd9ebe6598b17` | 对真实 Manifest 文件 SHA 重算 | ✅ |
| Inventory | `inventory@db903fb265cd4a9c` / `db903fb265cd4a9c07e38fe5e8054321e9f91cd23f99e6610feb4cd5c7bd4198` | 对 Inventory 记录（去自身 sha 字段）canonical 重算 | ✅ |
| Selection | `selection@1b41cc69572f0011` / `1b41cc69572f0011719bf2b08ed672e823ee4f8652de88b946a805493ce5274a` | 对 Selection 记录（去自身 sha 字段）canonical 重算 | ✅ |
| CandidateSet ID/SHA | `finite-cluster-set-4861501e1718c42d3adc` / `4861501e…be6` | 用官方排除项 `{candidate_set_id, candidate_set_sha256}` 重算 | ✅ |
| candidate 存在于 CandidateSet | `finite-cluster-acbde1b1ec16076e3221` | 唯一匹配 | ✅ |
| candidate fingerprint | **receipt 未携带** | 从 CandidateSet 用官方排除项 `{candidate_id, candidate_sha256, fingerprint}` 重算 = `acbde1b1ec16076e32215599afe86ae201649f32ef3b810385db4c58206c8e23` | ⚠️ 可外部重算，但 receipt 本身不自带 |

### B.4 绑定完整性矩阵

| 可绑定项 | 是否携带 | 说明 |
|---|---|---|
| producer Run ID | ✅ | `project-df70061a019647ea` |
| target ID | ✅ | `target-cluster-321ffd8734` |
| candidate ID | ✅ | `finite-cluster-acbde1b1ec16076e3221` |
| candidate fingerprint | ❌ | 未携带 `candidate_sha256`（可外部重算） |
| CandidateSet ID + SHA | ✅ | 均携带且可复核 |
| Manifest ID + SHA | ✅ | ID 为本地派生 `manifest@<sha[:16]>`；SHA 可复核 |
| Inventory ID + SHA | ✅ | ID 为本地派生 `inventory@<sha[:16]>`；SHA 可复核 |
| Selection ID + SHA | ✅ | ID 为本地派生 `selection@<sha[:16]>`；SHA 可复核 |
| structure path identity | ❌ | 不携带任何 structure path/URI |
| exact structure SHA | ❌ | 不携带；structure SHA 只在 Validator receipt 的 `output_sha256s.builder_structure` 中 |
| source EvidenceRefs | ❌ | 不携带 |
| 签名 / custody / Artifact ID | ❌ | 无 |

### B.5 是否可作为官方 Selection

**不能。** receipt 自身明确声明：
- `classification = LOCAL_EXECUTION_BINDING`、`status = FOR_REVIEW_ONLY`；
- `notes` 明说：**NOT** an official Data_analysis Artifact，**NOT** a Selection Artifact，**NOT** scientific approval，**NOT** Freeze；
- `manifest_id` / `inventory_id` / `selection_id` 是本地派生的内容地址（`<record>@<sha256[:16]>`），因为官方记录只有 SHA、没有对象 ID；
- 官方 Selection 记录本身是 **target-only**（`mode = SPECIFIED`、只有 `selected_target_ids`），**不含 candidate 字段**；candidate 绑定只存在于这份 QA receipt 中。

因此：
- **PASS**：对 Run / target / candidate ID / CandidateSet / Manifest / Inventory / Selection 的**内容哈希绑定可独立复核**；
- **BLOCKED**：对 **structure 字节**与 **source EvidenceRefs** 的绑定，以及作为**官方 candidate-bound Selection** 的地位。缺失/不可信项已在上表逐条列出。

**B 项裁定：PASS（有限范围，见上）；官方 Selection / structure / EvidenceRef 绑定 BLOCKED。**

---

## C. 命令与退出码

全部在 Issue #238 工作目录执行，使用固定 venv（CPython 3.12.4）。日志保存在 `logs/`（未上传）。

| 脚本 | 用途 | exit |
|---|---|---|
| `reports/recompute_receipt.py` | A：按 importer 规则重算 digest / report_id | 0 |
| `reports/analyze_206_seal.py` | A：检验 seal 时机假设 | 0 |
| `reports/rerun_validator_check.py` | A：用 PR #195 HEAD 在新 scratch 重跑并比对字节 | 0 |
| `reports/trace_persist.py` | A：观察到达 `_persist` 的对象 | 0 |
| `reports/find_nonstring_keys.py` | A：定位非字符串键 | 0 |
| `reports/audit_legacy_receipt.py` | B：receipt 身份/哈希/绑定矩阵 | 0 |

所有对历史 Run 的访问均为只读；Validator 回放只写入本任务的新 scratch 目录，未触碰 `<ISSUE206_DIR>` 下的任何文件。

---

## D. 硬边界

- 未修改源码/测试/配置/依赖。
- 未写历史 #206 / #219 Run 或 state DB。
- 未重跑 Builder、未生成坐标、未 CP2K/DFT/弛豫/HPC/SSH/SCP/Slurm/Workflow。
- 未提交 Owner DecisionRecord、未登记/审批 Artifact、未 Approval/Freeze。
- 未上传私有文件、文档内容、结构/坐标、原始日志或绝对路径。
- 仅新增独立 QA 分支的脱敏证据；未 push main/integration/任何产品 PR 分支。

---

## E. 结论与最小下一步

1. Issue #238 A 项已闭合：#232 REPORT.md 的 `validation-report-3d03713b…` 正确；evidence.json 的 `e6a8e7a0…` 应作废并替换为 `validation-report-3d03713bd967c78666c47f08`。原始 receipt 维持原样，PR #224 importer 继续对其 fail-closed 是正确行为。
2. Issue #238 B 项已闭合：`c332776b…` 可作为 **LOCAL_EXECUTION_BINDING** 审计锚点，但不得当作官方 Selection；若下游要绑定 structure 字节与 EvidenceRefs，必须由官方候选/证据链提供，不能由该 receipt 补足。
3. 无需任何实现改动即可关闭本诊断；如需继续 Cu13 downstream，仍需先解决 #226 secondary-evidence 生产者与官方 candidate-bound Selection（见 #227/#232 的 blocker 记录）。
