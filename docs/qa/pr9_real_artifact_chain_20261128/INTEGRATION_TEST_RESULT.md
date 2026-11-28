# 真实 API 集成测试结果

命令：`python -m pytest -q tests/integration/test_data_analysis_pr11_artifact_chain.py`

## 结论

**FAIL（不是 SKIP，也不是 PASS）**：`1 failed`，退出码 `1`。
环境变量已生效（测试未 skip），真实 Data_analysis API 被实际调用；失败发生在测试后段的 Dossier 构造处。

## 失败点

```
tests/integration/test_data_analysis_pr11_artifact_chain.py:206
E   KeyError: 'package_id'
```
失败语句：
```
"package_id": package_ref["package_id"],
```

根因（源码位置）：
`pipeline_contracts/literature_acquisition/literature_evidence.py:239-246` 的 `persist_literature_evidence_package()` 返回
`status/artifact_id/sha256/canonical_sha256/path/resolved_path/parent_artifact_ids/source_system/mock`，
**没有 `package_id` 键**。测试与实现返回契约不一致。本 Agent 未修改代码，交由 Agent B。

## 失败前已实际通过的真实 API 步骤（由 pytest 断言推进证明）

| 检查 | 结果 |
|---|---|
| `PIPELINE_DATA_ANALYSIS_SOURCE_ROOT` 生效、未 skip | 通过 |
| `build_data_analysis_integration()` 的 `api_commit == 489ac0da…` | 通过 |
| `data_analysis.register` 模块来自指定 checkout `src` | 通过 |
| MAIN PDF 登记 `source_class=literature_document`、SHA 一致 | 通过 |
| SI ZIP 登记 `source_class=literature_document`、SHA 一致 | 通过 |
| 派生 `main_analysis.md` 位于 `data/derived`、父 ID 正确、resolver SHA 一致 | 通过 |
| ZIP 中的 SI member 作为派生 Artifact、父 ID 为 SI ZIP、resolver SHA 一致 | 通过 |
| `build_literature_evidence_package()` + jsonschema 校验 | 通过 |
| `persist_literature_evidence_package()` 返回 `status=REGISTERED`、SHA 一致、父 ID 包含全部来源 | 通过 |
| Dossier 构造（`package_ref["package_id"]`）| **失败** |

## 从 pytest 临时产物读取的真实 Artifact 记录（非 Mock）

- MAIN：`ART-4523A79DAE14439C`，`original_as_received`，`literature_document`/`pdf_document`，SHA `eb27fdd51cc748958d33a06d3130fca140c86e40cafdaf480f163b7709701725`
- SI ZIP：`ART-E178ACAA6D754F90`，`original_as_received`，`literature_document`/`zip_archive`，SHA `8dd947760c9fa9451c13c91822b14b20ad80651f6964c8e644d10dd317d3f9c5`
- 派生 MAIN 分析：`ART-315AF8FBE612463F`，`generated`/`markdown`，父 `ART-4523A79DAE14439C`，SHA `c15dc28ee5abfb842cc888a53a3cd3d616239935c4206faade903b3271c249f3`
- SI member：`ART-E78D51C3BB654AFB`，`generated`/`pdf_document`，父 `ART-E178ACAA6D754F90`，SHA `30a80df64143d701f21928064c1abb3d023b6f199c21aae86ea51c86f88d5346`
- Literature Evidence Package：`ART-461A7EF7A7C64123`，`generated`/`json_records`，父 ID 包含上述四个，SHA `c181f1c0c2b84609d57b492a334b2d02005b00ece64730f31c4786c9bfddccab`

以上均为真实 Data_analysis API 产生的记录（非 Fake、非 mock ID 前缀）。

## 未执行到 / 未验证

- Dossier 登记为真实 Artifact：未执行（测试在 Dossier body 构造处失败）
- WorkflowStore 保存 Artifact ID/SHA/父子引用：未执行
- 错误输入拒绝（未登记父 ID、`data/derived` 外路径、篡改 SHA）：未执行
- 重复原始输入 Artifact 测试：未执行

不把失败前步骤通过写成整条链路 PASS。
