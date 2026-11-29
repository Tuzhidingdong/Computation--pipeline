# T3-WINDOWS 本地 Windows 验收报告（tester only）

派单：PR #23 comment `7254902368`（对应原任务 `7254798338`）。角色：只读验收，未修改任何生产代码、测试、配置或 PR；未安装/升级依赖；未运行 CP2K/HPC/Slurm。

## 0. 逐 SHA 结论

| Checkout | 精确 SHA | 结论 |
|---|---|---|
| T3 — PR #23 `parallel/structure-builder-adapter-20261129` | `666d8cfe70eba8d719bb9b23bc56f3fcc641cdac` | **PASS** |
| T2 Planner — PR #25 `parallel/model-recipe-planner-20261129` | `3dddebb3480927ff5d16d2b9a0a48b50cc7bfdc4` | 固定检出并核对；本派单未要求单独跑测试 → **NOT RUN（按派单）** |
| T2→T3 组合 — PR #29 `agent-b/finite-cluster-t2-t3-combined-20261129` | `cf7c90d1bfa53ba816b4b152755bebd931409943` | **PASS**（含阻断分支 PASS） |

三个 checkout 均为独立 detached worktree，测试前 `git rev-parse HEAD` 与要求 SHA 完全一致，`git status --short` 为空；测试完成后再次检查仍为空。

## 1. 环境

- Windows 10 Enterprise G，build 19044
- Python 3.12.4（`D:\Anaconda\python.exe`）
- pytest 9.2.0（`D:\Anaconda\Lib\site-packages\pytest\__init__.py`）
- ASE 3.29.0（`D:\Anaconda\Lib\site-packages\ase\__init__.py`）
- 使用机器现有环境；未安装、升级或替换任何依赖。

完整环境记录：`logs/environment.txt`。

## 2. T3 独立检出（`666d8cf…`）

命令与退出码：

```
python -m pytest -q tests/scientific_planning/test_structure_generation_adapter.py
  → exit 0; 17 passed, 1 skipped, 3 subtests passed, 5 warnings
```

日志：`logs/t3_focused_pytest.txt`。

### 注册路由与调用链（实际执行，非 CI 推断）

- `plugin_routes()["finite metal cluster"]` → `status=SUPPORTED`，`entrypoint=build_finite_metal_cluster`，`provider=ASE native ase.cluster constructors (unary isolated clusters only)`，依赖 `ase>=3.23`。
- `MODEL_PLUGIN_REGISTRY.invoke("build_finite_metal_cluster", params, output_dir=...)` → 四条路径均 `STRUCTURE_BUILT_FOR_REVIEW`。
- `execute_model_recipe(recipe, output_dir=...)` → `STRUCTURES_BUILT`；候选 `builder_id=ase_finite_metal_cluster`、`atom_count=13`、`composition={"Cu":13}`、`data_classification=SYNTHETIC`、`readback=PASS`、文件 SHA-256 `7c032dd8980874fdd35776f25eb5dbfe82a60e12419ca7ad4f3a2b06dfdfd918` 与声明一致。证据：`artifacts/t3_recipe/t3_recipe_probe.json`。

### ASE 原生四路径（全部 SYNTHETIC 参数，非 CORR）

| 路径 | 显式 SYNTHETIC 参数 | 状态 | 原子数 | 组成 | PBC | 文件 SHA-256 | readback 最大坐标差 (Å) |
|---|---|---|---|---|---|---|---|
| Icosahedron | shells=2, a=3.615 Å, vacuum=5.0 Å | STRUCTURE_BUILT_FOR_REVIEW | 13 | Cu13 | `[F,F,F]` | `3c35fbb1614d14f86a65b15168bc56aa054d7b3c3cb0bad57fc6e700a1adea03` | 4.70e-09 |
| Decahedron | p=2,q=1,r=0 | STRUCTURE_BUILT_FOR_REVIEW | 7 | Cu7 | `[F,F,F]` | `5e5bda5c6f53d085d849a7f04a99cea4720b2188e23b4b1a6b08f1124811caf0` | 4.74e-09 |
| Octahedron | length=3, cutoff=0 | STRUCTURE_BUILT_FOR_REVIEW | 19 | Cu19 | `[F,F,F]` | `e93758348f20dcd39f219c3fd386cd21ff91684b4860089308b4cb4e3f2504b5` | 0.0 |
| Wulff | surfaces `[[100],[110],[111]]`，energies `[1.0,1.2,1.4] eV/Å²`，target=13，fcc，rounding=closest | STRUCTURE_BUILT_FOR_REVIEW | 13 | Cu13 | `[F,F,F]` | `2a44ee4ceb8ca4c15bcd3d570d7ea12793a3dcdad5be2c83de6157f97fa3ea8e` | 1.78e-15 |

Wulff 的晶面与表面能均为**显式 SYNTHETIC 测试值**，不是 CORR 科学参数。每次输出均验证：文件存在、SHA-256、原子数、元素组成、坐标有限、PBC=False、ASE read-back 原子数/元素/坐标与 builder 声明一致。原始 extxyz 见 `artifacts/t3_recheck/<shape>/ase_finite_metal_cluster.extxyz`，机器可读结果见 `artifacts/t3_recheck/ase_paths_probe.json`（与 `artifacts/t3/` 同源；`t3_recheck` 额外带 `expected_composition`）。

Icosahedron 的 probe 文件 SHA (`3c35fbb…`) 与仓库测试/独立 recipe 执行的 SHA (`7c032dd…`) 不同，原因是 extxyz 元数据注释不同（probe 直接经 registry invoke，recipe 路径写入 recipe provenance）；几何（原子数/组成/坐标）一致，且两者 SHA 均与各自声明匹配。

## 3. T2→T3 组合检出（`cf7c90d…`）

命令与退出码：

```
python -m pytest -q tests/scientific_planning/test_structure_generation_adapter.py tests/scientific_planning/test_model_recipe_planner.py
  → exit 0; 41 passed, 3 subtests passed, 6 warnings
```

日志：`logs/combo_focused_pytest.txt`。同一组四条 ASE 原生路径在该检出上再次实际执行，结果（SHA/原子数/组成/PBC/readback）与上表一致；证据 `artifacts/combo/ase_paths_probe.json` 与 `artifacts/combo/<shape>/*.extxyz`。

### Planner → 标准 ModelRecipe → 注册 Builder（实际调用）

| 场景 | Planner status | recipe status | construction_steps | 执行结果 |
|---|---|---|---|---|
| Cu13 完整 SYNTHETIC 参数 | READY | READY_FOR_REVIEW | 1 步 `build_finite_metal_cluster` | `execute_model_recipe` → `STRUCTURES_BUILT`，候选 SHA `303b11babbf30a9b7c25e87a36b1d0bd41343b2f5f4c0281e76c1188fa4de946`，13 原子 Cu13，readback PASS |
| Cu13 缺少形貌/晶格/真空参数 | **BLOCKED** | BLOCKED | `[]` | 未执行；`evidence_gaps` 明确列出 `shape`、`lattice_constant_angstrom`、`vacuum_angstrom` 为 `MODEL_CONSTRUCTION_INPUT_MISSING`，未补默认形貌或晶格 |
| `{"Cu":12,"Sn":1}` 多元素 | **TOOL_UNAVAILABLE** | BLOCKED | `[]` | `execute_model_recipe` → `IMPLEMENTATION_GAP` (`RECIPE_NOT_EXECUTABLE`)；`implementation_gaps` 两条 `FINITE_CLUSTER_ALLOY_ORDERING_UNAVAILABLE`；输出目录不存在、候选文件 0；未降级为 unary Cu 成功 |
| 两个冲突科学声明（icosahedron 与 decahedron 均 CONFIRMED） | **DECISION_REQUIRED** | DRAFT | `[]` | 生成 `GENUINE_SCIENTIFIC_DECISION` 提案（`recommended_option_id=null`，`AWAITING_USER_APPROVAL`），未自行选择形貌 |

SnCu 与 Planner 阻断的完整证据：`artifacts/combo/planner_probe.json`。其中 SnCu 场景明确证明没有产生候选文件，也没有把多元素输入伪装成单元素成功。

## 4. 未覆盖项与边界

- 未运行 CP2K、HPC、Slurm、SSH；未注册或提交任何计算。
- 未使用真实 CORR 科研数据；所有结构均为显式 SYNTHETIC 测试夹具，不代表真实 Cu13/Cu20/SnCu20 已解决，也不构成科学批准。
- PR #25 单独检出仅固定 SHA 并核对干净状态；本派单没有给出 T2 单独测试命令，因此未单独运行其测试（组合检出已覆盖其 Planner 代码）。
- 未运行仓库全量 pytest，只运行派单指定的测试文件。
- 未验证 alloy-ordering 路线（当前接口明确不可用，属预期阻断）；未验证 Wulff 的 CORR 表面能（未提供，不得猜测）。
- 关键截图：未生成（非必需项）；原始 extxyz、SHA、日志与机器可读结果均已上传。

## 5. 结论

T3 PR #23 与 T2→T3 组合 PR #29 在 Windows 本地、现有 Python/ASE 环境下按精确 SHA 验收 **PASS**：路由可用、四条 ASE 原生路径均真实落盘并 read-back 一致、Planner→recipe→Builder 组合链可用；多元素 SnCu、缺少必需参数、冲突科学声明三类负向路径均按要求 fail-closed。PR #25 仅按派单固定检出。没有修改任何源码或 PR，没有合并，没有把 synthetic 结构称为科学结论。
