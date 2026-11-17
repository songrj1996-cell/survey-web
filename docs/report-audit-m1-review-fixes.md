# M1 复验补修 T1–T3 交接

日期：2026-11-17。状态：本地补修及离线验证；待 Claude 对本次独立提交复验。生产仍为 **NO-GO**。

## 授权、基线与范围

用户明确批准六个文件的 T1–T3 修改、隔离验证及自测通过后一次独立提交。
工作树：`C:\Users\admin\.codex\worktrees\postwrite-m1-review-fix\survey-web`；
分支：`codex/bugfix-m1-registration`；父提交：`7e132aea8b62c94be2d0bce999aa367902b5a65a`。
原 M1 三个提交保持不变：B4 `22b8af6`、B5 `2a984db`、B6 `7e132ae`。

| 文件 | 本次修改 |
|---|---|
| `app/services/report_audit_registration.py` | T1：碰撞计数、失败记录、no_claim 分类入口的 span 对象类型保护 |
| `scripts/run_report_audit_offline_tests.py` | 纳入补测及独立的父提交、三处变异证据；父基线固定到本次实际父提交 |
| `tests/test_report_audit_m1_review_fixes.py` | 新增 14 个测试方法，覆盖 T1–T3；不修改既有测试断言 |
| `docs/report-audit-m1-b4.md` | 更正 B1 引入归属 |
| `docs/report-audit-m1-b6.md` | 更正 B1 引入归属，保留原始历史诊断证据 |
| `docs/report-audit-m1-review-fixes.md` | 本交接、测试对照与验证边界 |

不包含 T4、T5、后续批次、合入、推送、部署或真实 data/ 操作。本轮零真实模型调用。

## 问题与实现

**T1 / B1**：B4 `22b8af6` 新增碰撞计数后，数字或量词条目的 span 为字符串等非对象时会抛 AttributeError，
C 已接收并计费记账，但同批正确兄弟条目也无法接收。B5、B6 继承；在 `2a984db` 上复现不代表它在 M1 前已经存在。

本次统一三处读取 span 的类型保护。临时局部变量在非对象时用空对象进行安全读取，
原始回执不改写，仍由原有坐标校验拒收非法条目并形成缺口；不添加吞掉全部异常的处理。
正确兄弟条目先保存并可交付 B。原有纠正键、终身三次额度、版本契约及模型提示词均不改变。
有效坐标、空对象、布尔偏移、错误 offset_unit 等规则继续受回归保护。

**T2**：只补测试。完全漏登量词走实际 `_registration_step` 与 JobStore 路径，
检查由正文哈希、全局码点位置、类型和 block_id 形成的精确纠正键、缺口原因、已接收请求的扣额，
真实 spawn 子进程重载后累计到三次、第四次不再派发，以及换 C 本地 ID 无法清零。
纠正成功只关闭该缺口，已接收兄弟条目及交付凭证不变。

**T3**：只补测试。构造 q1/r7 已在任务允许来源、主次材料及背景引用内，
但发言者本人来源只有 q1/r6 的输入，避免其他白名单校验抢先拒收。
单独引用他人、混合本人和他人两种情况都必须被本人归属校验拒收；合法引用及完整背景正常交付。

## 需求—测试对照

以下方法均属于 `tests.test_report_audit_m1_review_fixes.ReviewFixTests`。
父提交为实际 `7e132ae` 源码加同一份新测试，不是用当前源码冒充父提交。

| 项 | 方法名 | 修复后 | 实际父提交 |
|---|---|---|---|
| T1 | `test_T1_numeric_invalid_span_types_reject_only_the_bad_item_in_all_D1_versions` | 通过 | 失败 |
| T1 | `test_T1_quantifier_invalid_span_types_reject_only_the_bad_item_in_all_D1_versions` | 通过 | 失败 |
| T1 | `test_T1_no_claim_numeric_and_quantifier_bad_spans_do_not_lose_good_items` | 通过 | 失败 |
| T1 | `test_T1_received_bad_numeric_response_preserves_good_delivery_and_targeted_retry` | 通过 | 失败 |
| T1 | `test_T1_three_malformed_quantifier_receipts_keep_siblings_and_cannot_dispatch_a_fourth` | 通过 | 失败 |
| T1 | `test_T1_coordinator_runs_good_B_work_despite_a_malformed_C_sibling` | 通过 | 失败 |
| T1 回归 | `test_T1_regression_valid_and_invalid_coordinate_objects_keep_the_original_rules` | 通过 | 通过 |
| T2 | `test_T2_wholly_omitted_quantifier_has_its_own_gap_and_received_attempt` | 通过 | 通过 |
| T2 | `test_T2_wholly_omitted_quantifier_keeps_three_attempts_after_real_process_reload` | 通过 | 通过 |
| T2 | `test_T2_changed_C_ids_cannot_reset_a_previously_wholly_omitted_quantifier` | 通过 | 通过 |
| T2 回归 | `test_T2_regression_corrected_quantifier_closes_only_its_gap` | 通过 | 通过 |
| T3 | `test_T3_quote_source_inside_task_but_outside_speaker_sources_is_rejected` | 通过 | 通过 |
| T3 | `test_T3_quote_mixing_own_and_other_sources_is_rejected` | 通过 | 通过 |
| T3 回归 | `test_T3_regression_real_quote_sources_and_background_are_delivered_separately` | 通过 | 通过 |

T1 六个方法证明新增修复；其余八个方法保护原有正确行为和补足 Claude 指出的测试缺口，
不宣称它们在父提交也会失败。父提交失败均为业务断言；AttributeError 被测试明确转成“不得整步崩溃”的失败，导入和语法错误为零。
数字与量词类型矩阵覆盖 v1.3.3、v1.3.4、v1.3.5，非法值含字符串、null、列表、整数、布尔值。

## 验证与证据

所有相对证据路径均位于本工作树 `.verification/postwrite-target-offline/validation/`，
属于未提交的隔离合成验证资料，不是运行时真实数据。

定向命令：

```powershell
python -B scripts/run_report_audit_offline_tests.py --suite m1-review-fixes --m1-review-evidence
```

定向最终证据 `2e3cfc5b/summary.json`：47 项 Python（含新增 14 方法）通过，失败、错误、跳过均为零。
父提交 14 方法中 6 个失败、8 个通过；41 条失败记录包含 subTest，不代表 41 个方法。
三处变异均在隔离副本里进行，不修改实际工作树 app/jobs 文件：

| 变异 | 改坏内容 | 被抓到的失败方法数 / 失败记录数 | 错误 |
|---|---|---|---|
| `review-span-guard` | 去掉碰撞计数对象类型保护 | 5 / 33 | 0 |
| `review-omitted-quantifier` | 把量词覆盖直接当成真，对应 Claude X1 | 2 / 2 | 0 |
| `review-quote-source` | 去掉引文来源属于本人来源的条件，对应 Claude Y6 | 2 / 2 | 0 |

每个 case 保留 `result.json`、`source-manifest.json`、`tests.log`；变异另有 `mutation.json`。
四份 case 使用相同测试 SHA-256：`229968774608b28b95e3504c01143cecb8929dfbecb848b2a44e41a78c97377b`。
runner 核实真实导入源码路径；父提交与变异的非零退出必须来自业务断言，不能用导入错误充数。

首轮 `dcbe6d2f` 因新测试把 calls 列表误当字典而失败，已修正测试读取方式；
该轮保留为失败历史，不作为通过证据。定向修正后通过才进入完整回归。

完整命令：

```powershell
python -B scripts/run_report_audit_offline_tests.py --suite related --checks --frontend --m1-review-evidence
```

完整最终证据 `a858b76f/summary.json`：**889 项 Python、139 项 Node 全通过**，Python 失败、错误、跳过均为零；
前端 12 个进程回执退出码均为 0（1 次测试及 11 次语法检查）。分层、app 编译、改动源码编译、
父提交与变异、源码不变、证据完整性检查全部通过。完整离线运行耗时 139.496 秒，不是报告生成速度。
完整运行再次得到上表父提交及三处变异结果，错误均为零。

`summary.json` 保留 44 个验证源码哈希；`parent-source-readback.json` 独立将父清单中 402 个原有源码
与实际父提交 Git archive 比对，全部一致，另 1 个为同一份新增测试。合计 403 文件。
提交后 `commit-readback.json` 将记录准确提交号、六个改动文件以及 44 个验证源码与提交内容的逐项哈希对照；
`requirements-results.json` 列出 14 方法的当前/父提交结果及三项变异统计。

真实模型 token、实际测试工作负载 HTTP 请求、真实数据读取尝试均为 0。
另有 5 个故意触发的隔离负控进程：2 次 HTTP、3 次真实数据路径访问尝试均在守卫内被拒绝，
不计入正常工作负载的零值。未预期拦截为 0。
Python 审计钩子与 HTTPX 守卫不是操作系统沙箱；Node 固定合成测试不继承 Python 钩子。
本轮无界面行为修改，不新增浏览器验收；Node 回归与历史 DOM 证据分别记录。

## 质量、速度与未验证项

质量：合成协调器证明一个坏 span 不再丢掉正确兄弟条目，坏条目不静默通过；
合法/非法坐标及来源归属回归通过。真实 C 输出此类错误的频率、真实 C/B 字段稳定性、实际报告语义质量未测。
本轮不改报告写作提示词、模型、材料和正文生成规则；离线通过仍不能当成真实报告质量验收。

速度：生产改动仅在既有遍历里增加/统一对象类型判断，无新增模型阶段，
可避免类型异常打断整批并浪费重试。正确兄弟条目恢复交付后可能产生原先未执行的 B 调用，
不能承诺总调用数或端到端耗时一定下降。本轮未进行真实六稿耗时测算，常量检查的实际耗时未单独测量。
T2/T3、运行器和文档没有生产运行时速度影响；新测试使离线验证增加运行量。

保留未完成项：T4 本地来源错配结果内容断言；T5 大报告建任务耗时测算与必要时优化；
真实 C/B 验收、表外量词频率、关停宽限生产配置、恢复协调器中途取消安全、断电持久性、长正文 DOM 性能。
旧批次合成速度数据及其测量边界不因本次补修而改变。批次 7 及以后未实施。

交由 Claude 仅复验本次补修提交及对应证据。Claude 尚未签发本次通过回执；
本交接不构成合入 main、推送、部署、真实数据操作或真实模型调用的授权。
