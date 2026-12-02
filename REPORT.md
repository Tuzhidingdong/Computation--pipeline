# Issue #225 本地执行：DRAFT ModelRecipe → Cu13 M=2/4/6 CP2K 输入预览（PREVIEW_NOT_FOR_EXECUTION）

**结论：官方 ModelRecipe schema 校验 PASS（两套代码基线均通过）；原 #206 结构字节/SHA 与 ASE 读回核验通过；正式 `prepare_cp2k_inputs` 路径只读尝试在第一个门处按设计失败（`RuntimeError: CP2K input preparation requires explicit model approval`）；通过 pinned chem-scitoolkit Builder 生成了三份独立 CP2K ENERGY 输入预览（M=2/4/6，同几何、未弛豫、未批准），官方 linter（cp2k-input-tools 0.9.3 `cp2klint`）对三份均返回 `passed`。全程未执行 CP2K、未弛豫、未 HPC、未注册、未 Approval/Freeze、未提交 Owner 决定。**

执行者：本机 Windows Local Agent，tester-only。未改任何源码/测试/配置/依赖/PR 分支；未 push/merge；未改原 #206 Run/Manifest/结构/receipt。

## A. 代码基线与精确 commit

| 项 | 值 |
|---|---|
| Pipeline 代码 | `<TEMP>/opencode/cp219_wt` = #214 `86cbeb61f43256b896fb20627fa29459f56168be` + #215 `41549b6834c213756d0d7666d8f5c931f7c2d7fd` + #216 `241fbab453b19f0de62015f002be8b40fafea6b2` 三次 clean merge → **本地组合 HEAD `0584677a587c92093af164773571178fa2048220`** |
| CP2K 输入 Builder（pinned） | `Tuzhidingdong/chem-scitoolkit` @ `2f5a65d62529ba1477a185dd6d13c9a233fbdf06`（PR #1；`<TEMP>/opencode/cst_pinned_wt`，clean） |
| Linter | `cp2k-input-tools==0.9.3`（`cp2klint`，本地 venv 安装成功，纯 Python wheel） |
| 输入 QA 分支 | `qa/cu13-modelrecipe-downstream-input-20261201` @ `8c810f9add4f6a0a668f26d7d1747ac50d9f9849`（只读；tarball 逐字节提取） |
| 解释器 | 隔离 venv：CPython 3.12.4；ase 3.30.0、pymatgen 2026.10.24、jsonschema 4.26.0、numpy 2.5.5、cp2k-input-tools 0.9.3 |

## B. ModelRecipe 官方 schema 校验

`validate_object(model_recipe, "ModelRecipe")` → **PASS**。
- 代码基线 `cp219_wt` HEAD `0584677a…`，schema `docs/architecture/schemas/scientific-planning.schema.json`（SHA-256 `f23ebcbadc1d84cadc3889b087e6d279209c90b87857e916c1e143bfb5f772fd`）。
- 交叉校验：输入分支自身代码 `8c810f9`（只读子进程）同样 **PASS**。
- 输入文件 blob SHA-1（git）：recipe `435f8cd0566d2981137a6edf5bbff2a7b35e9a60`、profile `11d7d03aca62d356271f616d01b80380cc54b85d`、README `1623965eb67636904d48e71e54f4ba0063388b20`；文件字节 SHA-256 见 evidence.json。
- Recipe 状态为 `DRAFT`、`provenance.formal_planner_status=NOT_A_FORMAL_PLANNER_OUTPUT`——如实标注，未提升为 READY。

## C. 原结构核验（未重跑 Builder）

- extxyz（`outputs/cp_issue206_20261201/builder/ase_finite_metal_cluster.extxyz`）：**6610 bytes，SHA-256 `e51b5231dd4a2853d78c457c4c036f2bf4b16e86b883a61763daf5d74e4a857c`，与钉扎值一致**。
- ASE 读回：13 原子、全部 Cu、PBC=[False,False,False]、坐标全部有限、原子 ID `Cu13:center` + `Cu13:shell:01..12`、info 键 `pipeline_finite_cluster_provenance_json` / `pipeline_finite_cluster_state`（原 Builder provenance 保留）。

## D. 正式下游路径只读尝试

`ProjectPipeline.prepare_cp2k_inputs(run_id=project-df70061a019647ea, ...)`（在 #206 Run 上；该入口在**任何写入之前**的阶段门检查处即返回）→ **`RuntimeError: CP2K input preparation requires explicit model approval`**（阶段门 `MODEL_APPROVAL != COMPLETED`）。后续门（FREEZE / CALCULATION_PLAN / DFT profile validated / approved Artifact）未到达。未伪造审批、未提升 DRAFT、未注册 Artifact、未创建 Workflow Run。

## E. BASIS/POTENTIAL 本地文件核验（未替换文件）

| 角色 | 文件 | 大小 | SHA-256 | 必需条目存在 |
|---|---|---:|---|---|
| basis | `BASIS_MOLOPT` | 126074 | `d41be95f447bc9707cef1827f38aa831d95146363fbf85cac7e98c0fd5656e2d` | `DZVP-MOLOPT-SR-GTH-q11` ✓ |
| potential | `GTH_POTENTIALS` | 125802 | `d9e5f7744eabc4aa05ebb7bf47e5df9d2df2abb3282064ce60b22eae69fbc249` | `GTH-PBE-q11` ✓ |

来源：本地 CP2K 7.1 data 目录（脱敏 `<CP2K_DATA>`）；deck 中仅引用文件名 `BASIS_MOLOPT`/`GTH_POTENTIALS`，未复制/替换文件。

## F. 三份输入预览（生成 + 官方 linter PASS）

生成入口（官方 pinned Builder 公共 API）：`CP2KInputBuilder(project_name="cu13_isolated_spin_preview", run_type="ENERGY", functional="PBE", cutoff_ry=500, rel_cutoff_ry=60).build_finite_system(**params)`，每种 M 单独调用；参数映射见 evidence.json（kind Cu=DZVP-MOLOPT-SR-GTH-q11/GTH-PBE-q11/valence 11；CHARGE 0（PROVISIONAL，profile 原文要求执行前复核）；UKS TRUE；ABC 30/30/30、PERIODIC NONE、PSOLVER MT、CUTOFF 500/REL_CUTOFF 60；EPS_SCF 1e-06；ADDED_MOS 60；SMEAR FERMI_DIRAC 300 K；MIXING BROYDEN_MIXING ALPHA 0.2 NBUFFER 5（n_buffer 为 pinned Builder 文档默认）；XC PBE + VDW `TYPE DFTD3(BJ)` `REFERENCE_FUNCTIONAL PBE`）。

| 文件 | M | 大小 | SHA-256 | cp2klint |
|---|---|---:|---|---|
| `cu13_M2_energy.inp` | 2 | 2299 | `161e128bd8c72d5aacc1fe9402684cfca19d1e2bb6dea443379bf84dd9449269` | **passed（rc 0，"All done! Happy calculating!"）** |
| `cu13_M4_energy.inp` | 4 | 2299 | `78fefb93ff14a2fdeb0c6e8916ad21a006875aa5808259758d07d1c9d9a00f19` | **passed（rc 0）** |
| `cu13_M6_energy.inp` | 6 | 2299 | `ca76c4e8a0bfdd5a5d2b2f6fcb3964676edb83787b27b5dbda99420f49e2ee5b` | **passed（rc 0）** |

每份 deck 均带文件头标注 `# PREVIEW_NOT_FOR_EXECUTION` 与 `IDEALIZED_UNRELAXED_NOT_APPROVED`。逐项文本校验 18/18 通过（13 Cu、UKS、MULTIPLICITY、RUN_TYPE ENERGY、ABC 30³、PERIODIC NONE、PSOLVER MT、CUTOFF 500/60、EPS_SCF 1e-06、MAX_SCF 100、&DIAGONALIZATION T、FERMI_DIRAC 300K、ADDED_MOS 60、BROYDEN 0.2、DFTD3(BJ)+PBE、KIND Cu q11、PREVIEW 标注）。三份之间仅 `MULTIPLICITY` 不同，方法/几何完全一致；未排序、未选基态。

几何说明：deck 坐标来自原 extxyz 的 13 个 Cu，Builder 按其文档化行为把整个团簇**刚性平移**至 30 Å 盒中心（profile `center_coordinates=true` 的请求行为）；团内 78 条距离最大变化 `2.7e-15 Å`（数值噪声级），无缩放/旋转/弛豫。

## G. MAX_SCF 与 SCF diagonalization 的处理（不发明）

- **MAX_SCF=100**：v4.1 源计划未钉扎；取自 pinned Builder 的**文档化公开默认**——`my_sci_toolkit/simulation/cp2k/builder.py:248`（chem-scitoolkit `2f5a65d6`，PR #1）`max_scf: int = 100`。来源与版本已在 evidence.json 记录，非 tester 自创值。
- **SCF diagonalization**：pinned Builder 无 `scf_diagonalization_method` 参数，`scf_method=DIAGONALIZATION` 时发出 `&DIAGONALIZATION T`，**不含任何算法子键**；未发明算法选择。Fermi-Dirac/Broyden 要求 `DIAGONALIZATION`（Builder 自身约束：OT 不支持 smearing/mixing）。

## H. 上游发现（ Builder/linter 契约缺口，需线上处理）

pinned Builder 的 `dispersion_model` 接受任意 `[A-Z0-9_()+-]+` token 并原样转发，因此连字符写法 `D3(BJ)` 能过 Builder 自校验，但官方 CP2K 关键字库（cp2k-input-tools 0.9.3 `cp2k_input.xml`，`PAIR_POTENTIAL.TYPE` 严格枚举 `DFTD2|DFTD3|DFTD3(BJ)`）拒绝（实测 `cp2klint` rc=1：`invalid keyword 'D3(BJ)'`）。本次按同一命名方法的 CP2K 合法拼写 `DFTD3(BJ)` 生成并通过 lint。建议线上在 Builder 侧把 dispersion token 对齐 CP2K 枚举（或在文档中钉扎合法 token 列表）。

## I. 明确未执行状态

`cp2k_executable_invoked=false`；`energy_evaluation=NOT_AUTHORIZED`；`geometry_optimization=NOT_AUTHORIZED`；`workflow_run_creation=NOT_AUTHORIZED`；`hpc_submission=NOT_AUTHORIZED`；`data_analysis_registration=NOT_AUTHORIZED`；`scientific_approval=false`；`freeze=false`；`owner_decision_submitted=false`；`Builder_rerun=false`（原结构字节未变，SHA 复核一致）；`candidate/Artifact 注册=false`；`CalculationPlan READY=false`。

## J. 命令（本机可复现）

```
set PYTHONUTF8=1
<WORKSPACE>/outputs/cp_issue225_20261201/venv/Scripts/python.exe <WORKSPACE>/outputs/cp_issue225_20261201/run_issue225.py
# exit 0；日志：reports/run_stdout.txt、run_stderr.txt
# cp2klint 调用（每份 deck 一次）：
<venv>/Scripts/cp2klint.EXE --base-dir <preview dir> <deck path>
```

## K. 最小下一步

1. **线上**：修正 pinned Builder 的 dispersion token 枚举校验（H 节），或在其文档钉扎 CP2K 合法 token。
2. **线上/owner**：若要把这三份 preview 变成正式 prepared input，必须走 `prepare_cp2k_inputs` 的正式门（Owner DecisionRecord → 批准 → Freeze → 已验证 CalculationPlan/DFT profile → 注册 Artifact）；当前按设计停在 `MODEL_APPROVAL` 门。
3. **owner 科学复核**：`CHARGE 0`（孤立 Cu13 中性假设）与 `MAX_SCF=100`（Builder 默认）需在执行前复核；M=2/4/6 保持为三个独立候选，不选基态。