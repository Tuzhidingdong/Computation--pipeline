# CP2K / Basis / Pseudopotential 只读就绪盘点

## 1. 本地 CP2K 二进制与版本检查

| 路径 | 文件类型 | 版本检查结果 |
|---|---|---|
| `<REDACTED_LOCAL_PATH> | ELF 64-bit（`7F 45 4C 46 02 01 01 03`） | **无法在本机 Windows 运行**。PowerShell 直接调用报“无法在管道中激活文档”；`Start-Process` 报“%1 不是有效的 Win32 应用程序”。`--version` 输出文件为空（0 bytes） |
| `<REDACTED_LOCAL_PATH> | ELF 64-bit（`7F 45 4C 46 02 01 01 00`） | 同上 |

结论：本机只有 Linux ELF 版 CP2K 7.1；**版本检查未成功执行**，不能把路径中的“7.1”当作运行时确认版本，也不能认为它满足冻结计划“CP2K 2024+”。远端 HPC 版本未查询（本轮禁止 SSH）。

## 2. Basis / Pseudopotential 文件

目录：`<REDACTED_LOCAL_PATH>
- `BASIS_MOLOPT`：存在；含 `Cu DZVP-MOLOPT-SR-GTH-q11`（行 971）与 `Cu SZV-MOLOPT-SR-GTH-q11`（行 962）。
- `GTH_POTENTIALS`：存在；含 `Cu GTH-PBE-q11`（行 2742）。
- **Sn-q14 缺失**：`BASIS_MOLOPT` 中 Sn 只到 `DZVP-MOLOPT-SR-GTH-q4`（行 1365）；`GTH_POTENTIALS` 中 Sn 只有 `GTH-PBE-q4`（行 3060），无 `GTH-PBE-q14`。
- C/O/H 的 q4/q6/q1 条目存在（本盘点未逐行展开）；Cu-q11 可用。

冻结计划锁定 `Cu-q11` 与 `Sn-q14`。因此现有本地数据集**不能满足 Sn-q14 的 KIND 组合**。

## 3. 缺失项与可信来源

- 缺失：与冻结计划一致的 **Sn q14 基组 + GTH-PBE-q14 赝势**，以及 CP2K 2024+ 的可执行环境/模块。
- 不要下载、安装或替换；应由用户提供 owner-approved CP2K 2025.2/2024+ 安装数据目录或批准的数据文件路径。
- 不要把 CP2K 7.1 的 q4 Sn 文件当作 q14 的替代（会改变价电子数与科学设置）。

## 4. 本轮禁止项遵守

未运行 CP2K 计算；`--version` 仅为版本检查且因 ELF/Windows 不兼容失败；未下载/安装任何文件；未连接 HPC。
