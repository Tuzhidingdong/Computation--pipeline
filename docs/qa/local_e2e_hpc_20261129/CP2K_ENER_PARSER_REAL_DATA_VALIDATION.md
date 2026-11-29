# 修正版 CP2K `.ener` 解析器真实数据验证（chem-scitoolkit PR #5）

依据：PR #20 评论 `issuecomment-7252133910`，启动条件由 `issuecomment-7252205826` 满足：线上实现 PR `Tuzhidingdong/chem-scitoolkit#5`，精确 head `9fdc9d8010b854fd0a79daf912738150d4044f05`（已用 `git ls-remote refs/pull/5/head` 核对），owner 报告 CI success；**未测试浮动分支名**。本报告为测试诊断，未开发算法、未改生产代码。结论：**PASS**。

## 0. 精确输入与固定代码

- 真实样本：前轮已下载的 UCAS-C1 / Job 172158 本地 QA 副本 `M0-1.ener`（未重新连接 HPC、未下载 369 MB `M0.out`）。
- 解析前 SHA-256：`0453242c3e054d0e97868d69fba580ea4019cddafca2fdebefa7757fc07dd54a`，与期望完全一致。
- 隔离 worktree：`chem-scitoolkit` PR #5 head `9fdc9d8010b854fd0a79daf912738150d4044f05`，clean；未编辑任何生产文件、未改本地既有 tracked checkout。
- 环境：Python 3.12.4，pandas 2.2.2，numpy 1.26.4；未安装 MDAnalysis / cp2k-input-tools，未安装新依赖。

## 1. 七个命名字段逐列对比（真实文件）

独立直接读取同一源文件：`pd.read_csv(..., sep=r'\s+', comment='#', header=None)`，并从文件头解析出 7 个字段标签：

`Step Nr.` / `Time[fs]` / `Kin.[a.u.]` / `Temp[K]` / `Pot.[a.u.]` / `Cons Qty[a.u.]` / `UsedTime[s]`

调用 `read_cp2k_energy_file()` 得到 7 个命名列（`step`, `time_fs`, `kinetic_energy_au`, `temperature_k`, `potential_energy_au`, `conserved_quantity_au`, `used_time_s`）。逐列与独立直读对应源列做**逐值精确比较**（`np.array_equal`）：7/7 PASS；151 行；全部有限；`time_fs` 单调不减。

关键语义证明：
- `potential_energy_au` 与第 5 列 `Pot.[a.u.]` 完全一致；
- `conserved_quantity_au` 与第 6 列 `Cons Qty[a.u.]` 完全一致；
- 两者在本样本中并非同一列；未把任一项标为通用 “total energy”。

## 2. fs→ps 与向后兼容 API

- `read_cp2k_energy_trajectory()` 返回三元组，顺序 `(time_ps, temperature_k, conserved_quantity_au)`，长度 3；位置映射未静默改变。
- 第 1 项 == 源 `Time[fs]` / 1000（逐值精确；样例：0 fs→0 ps，20 fs→0.02 ps）；第 2 项 == `Temp[K]`；第 3 项 == `Cons Qty[a.u.]`，且**不等于** `Pot.[a.u.]`。
- 新 docstring 明确写 `conserved_quantity`，并声明“不是通用总能量”；向后兼容检查 PASS。

## 3. 测试

| 命令 | 退出码 | 结果 |
|---|---|---|
| `python -m pytest -q --basetemp <SHORT_TEMP>\ener-targeted tests/test_simulation.py -k cp2k_energy` | 0 | 3 passed, 5 deselected |
| `python -m pytest -q --basetemp <SHORT_TEMP>\ener-full tests/` | 0 | 17 passed |

## 4. 边界

未做 RDF/MSD/扩散计算；未做科学解释；未安装 MDAnalysis；未下载 `M0.out`；未运行 CP2K/Slurm/HPC；未修改本地源文件、registry、生产仓库或 PR；未上传原始行值、私有路径或凭据。报告仅含 SHA、版本、行数、有限/单调检查、逐字段比对状态、命令与退出码。

机器可读结果：`CP2K_ENER_PARSER_REAL_DATA_VALIDATION.json`；完整 stdout/stderr 日志保存在本地 QA 目录，未上传原始样本。

