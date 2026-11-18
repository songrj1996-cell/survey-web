# M2 W0：独立防御补测与证据基线

授权：用户批准 W0–W7、D-1～D-6，各项自测通过后分别提交；零真实调用，不合入、不推送、不部署、不操作真实 data/。

范围仅三个文件：`scripts/run_report_audit_offline_tests.py`、`tests/test_report_audit_m2_w0.py`、本文档。不改生产代码，不改既有测试断言。

## 基线与证据

实际父提交：`8fb5f613cfb54c8d597142feb8670ccfa835eb0c`。协议隔离基线恢复为 `2a984db1a96f0577b738b6f094e3ce743022dce2`，即 M1 数字、身份、主次实施前；既有协议测试的 manifest.ref 断言原样保留。

历史证据父提交独立选择：批次 3→`9d80c9e`，4→`5201595`，5→`22b8af6`，6→`2a984db`，M1 补修→`7e132ae`。M2 使用 `--evidence-parent`，默认实际 HEAD；不能再拿协议隔离常量当各项证据的父提交。

命令：`python -B scripts/run_report_audit_offline_tests.py --suite related --checks --frontend --m2-evidence w0`。

最终证据：`.verification/postwrite-target-offline/validation/4d12628d/`，含完整回归、逐个父源码/变异副本清单、逐项日志、源码哈希与隔离防护证据。另保留 `8ec18395`（同语义 CRLF 版本完整通过）与 `888fa1c7`（最后一个变异定位字符串不唯一，未作为通过证据）。最终源码统一 LF，按最终哈希交付。

## 需求—测试对应

以下方法均在 `tests.test_report_audit_m2_w0.W0Tests`。表内方法名须与此前缀拼接，构成完整可加载测试 ID。

| 要求 | 出处 | 测试方法 | 实际父提交 | 本次 |
|---|---|---|---|---|
| O1 基线分离 | M2 §4 W0/O1 | `test_O1_protocol_baseline_and_each_historical_parent_are_separate` | 业务断言失败；无独立映射 | 通过 |
| T6a 保留已接受本地 ID | M2 §4 W0/T6a | `test_T6a_local_ID_cannot_relocate_an_accepted_item_to_an_uncovered_sentence` | 通过，既有防御回归 | 通过；单点变异失败 |
| T6a 换 ID 不得覆盖 | 同上 | `test_T6a_new_ID_cannot_cover_an_accepted_item_even_without_pending_targets` | 通过，既有防御回归 | 通过；单点变异失败 |
| T6a 冻结条目变更保护 | 同上 | `test_T6a_frozen_item_mutation_is_rejected_after_registration` | 通过，既有防御回归 | 通过；单点变异失败 |
| T6b span 收窄 | M2 §4 W0/T6b | `test_T6b_original_span_narrows_ambiguous_candidates_to_the_second_occurrence` | 通过，既有防御回归 | 通过；单点变异失败 |
| T6b 不能只找第一次 | 同上 | `test_T6b_candidate_search_does_not_stop_at_first_unselected_occurrence` | 通过，既有防御回归 | 通过；单点变异失败 |
| T6c 独立交付摘要 | M2 §4 W0/T6c | `test_T6c_delivery_hash_alone_is_checked_when_the_registered_revision_is_unchanged` | 通过，既有防御回归 | 通过；单点变异失败 |
| T6c 独立清单摘要 | 同上 | `test_T6c_manifest_hash_alone_is_checked_when_body_and_blocks_are_unchanged` | 通过，既有防御回归 | 通过；单点变异失败 |
| T4 错人 issues 内容 | M2 §4 W0/T4 | `test_T4_coordinator_retains_complete_local_identity_issue_contents` | 通过，既有防御回归 | 通过；清空 issues 变异失败 |

九个测试方法；八个是强化既有保护的测试，父提交本来通过，不宣称新增生产修复。O1 是新增运行器行为。父提交九项中一项失败、八项通过，错误 0；失败来自业务断言。

## 九个独立变异

| 变异 | 独立去掉的判断 | 抓到的测试 |
|---|---|---|
| 0 | 已接收本地 ID 拒收 | T6a 本地 ID |
| 1 | 换 ID 覆盖已接收位置的拒收 | T6a 换 ID |
| 2 | `_mutate` 冻结条目字段检查 | T6a 冻结条目 |
| 3 | `original_span` 位置收窄 | 两个 T6b |
| 4 | 重复原句继续查找 | 两个 T6b |
| 5 | accepted_registration_hash | T6c 交付摘要 |
| 6 | registration_manifest_hash | T6c 清单摘要 |
| 7 | 保留本地 source_identity.issues | T4 |
| 8 | 批次 4 历史父提交映射 | O1 |

每个变异只改一个条件或输出点；均需业务失败且错误 0 才算抓到。具体文件、行号、改前/改后及失败测试全名见各 `mutation.json`、`result.json`。变异只作用于独立副本；完整回归后复核工作树源码哈希未变。

## 验证与实际影响

完整 898 项 Python、139 项 Node 测试通过；分层、app/改动源码编译、九个变异、实际父提交和证据完整性检查通过。旧协议及原有 889 项保留，生产源码与父提交完全相同；协议隔离对照覆盖 M1 三项生产变更之前的基线。具体结果以最终 `summary.json` 为准。

正常验证真实 HTTP 0、真实数据访问 0、真实模型 token 0。防护负向对照故意尝试的两个 HTTP 和三个受保护数据访问均被拦截，单独记账，不与正常验证混算。

报告质量、运行速度：暂未发现直接运行时影响，依据是生产代码未改；仅开发验证耗时增加。未改任何既有测试断言。W1 测量与 W2 等改动不属于本提交。

整体仍为 NO-GO；本项通过不代替真实 C/B 稳定性、生产关停宽限、断电持久性、长 Markdown DOM 等验收。本项没有新增待修生产问题。
