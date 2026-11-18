# M2 W5：v1.3.6 范围核验与独立状态

用户已批准 W0–W7、D-1 至 D-6，并允许每项自测后单独提交。本项实际父提交为 f38f61836ce4dddb511bceda4ca713b11f6b25d1。没有合入、推送、部署、真实模型调用或真实 data/ 操作。整体 NO-GO。

## 实现与版本边界

新规则版本为 `target-rules-v1.3.6`，只新增发布契约，不覆盖 v1.2 或 v1.3.1–v1.3.5。独立配置 `REPORT_AUDIT_RANGE_ENABLED` 默认 false；此配置修改会影响部署或运行环境，但本次未修改实际 .env 或启用开关。

开关在 create_job 创建时保存为 `audit_features.range_enabled`，随后由不可变字段检查及子任务快照检查共同保护；运行配置改变不改变既有任务。原意任务及 Python 客观计算仍执行，主观范围任务在关闭时不派发。D3 必要材料门禁及已有缺口继续保留。

阈值：全部/所有为 x=N；过半、多数/大多数为 x/N>50%；绝大多数为 x/N≥80%；少数为 1≤x 且 x/N<50%。N 必须来自完整、去重、冻结的有效群体；空群体、缺分片、重复玩家和无效区间拒绝进入计算。粗区间“全部/所有”仅 [N,N] 相符，U=N−1 为边界不明，U<N−1 为不符；精确路径仍要求严格相等。

量词识别清单与阈值表独立，未覆盖词不套近义词、不抛“缺阈值”异常。`range_check` 为 evaluated 或 not_evaluated，未评估原因 feature_disabled/rule_not_covered、verdict=null。范围与比较按六行表合并；客观计算、原意及来源结果保持独立，未评估不能压掉独立问题。

新版本接口返回它自己的协议描述及冻结开关；旧版本接口 payload 保持原状。前端只在新版本区分真实歧义、材料缺失、执行未完成、规则未覆盖、功能关闭；错引与原意分别展示；限定材料支持只说明对应来源性质。旧版本尚未返回前端所需版本字段的问题仅登记，未扩大修复。

关闭后补范围核验须走 W3 独立修订。新任务重新交 B，旧任务文件、原材料和原 C 数量口径不变。v1.3.6 修订接收时，平台只允许原 C quantity 加准确的 id/count_method 派生字段；先逐字段核对再以原口径调用 W3 材料守卫，实际快照保留完整派生字段。不会把派生字段当作 C 补写，也不改变旧规则修订路径。

## 验证与证据

最终证据：`.verification/postwrite-target-offline/validation/3951c910/summary.json`。完整命令 `python -B scripts/run_report_audit_offline_tests.py --suite related --checks --frontend --m2-evidence w5`；985项Python、155项Node全通过，边界及编译检查通过；真实HTTP/真实数据读取/真实模型token均为0。61个源码哈希在提交前逐个核对暂存区，并在提交后回读。

实际父提交21方法：18方法业务断言失败、3方法为通过的旧行为保护，908个失败记录含参数化子用例，错误0；Node新行为5项失败、旧版保护1项通过。8个独立变异全部抓住，错误0。

parent: Python断言失败908、错误0；Node失败5；
mutation-0: Python断言失败8、错误0；Node失败0；
mutation-1: Python断言失败6、错误0；Node失败0；
mutation-2: Python断言失败15、错误0；Node失败0；
mutation-3: Python断言失败2、错误0；Node失败0；
mutation-4: Python断言失败14、错误0；Node失败0；
mutation-5: Python断言失败1、错误0；Node失败0；
mutation-6: Python断言失败1、错误0；Node失败0；
mutation-7: Python断言失败0、错误0；Node失败1。

六个旧协议完整冻结输入、请求、阶段契约、计算输入、范围及聚合 payload 均与实际父提交完全一致，详见 `m2-w5-cases/parent/result.json` 与 `legacy-current.json`。

真实 Chromium 合成 DOM：`.verification/postwrite-target-offline/validation/575db52a/m2-w5-browser/browser-result.json`，10/10 场景通过，另有真实筛选器点击通过。包括五类状态、来源限定措辞、引用/原意分区、模型 HTML 只作文本、D3 缺口、旧版保护。source-manifest.json 固定实际审阅 JS 与 HTML 哈希。临时 127.0.0.1:8770 静态服务已停止；未启动应用。这不是完整页面或正式质量验收。

旧协议保护使用同一新测试分别运行在实际父源码和当前源码，比较六个版本的完整冻结输入、C 请求、四阶段契约、范围任务、聚合和精确计算结果。只固定计时器，使 elapsed_seconds 确定；不删除或忽略结果字段。原始 payload 与哈希均保留。

历史中间证据保留：989701da、45bb449a、486bbda1 是开发测试失败；2d921450、ff9d220f 是补充证据脚本漏传夹具参数；e890e79a 的业务测试、父提交、8 个变异和旧协议哈希比较通过，但测试源码在运行中修订，source_unchanged=false，因此不作为最终通过凭证。

## 需求—测试对照

| 要求编号 | 原文出处 | 测试全名 | 实际父提交结果 | 本提交结果 |
|---|---|---|---|---|
| W5-01 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5Tests.test_RANGE_DISCRETE_01_every_integer_at_all_four_population_sizes` | 业务断言失败 | 通过 |
| W5-02 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5Tests.test_RANGE_THRESHOLD_01_rough_intervals_cross_proportion_and_existence_boundaries` | 业务断言失败 | 通过 |
| W5-03 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5Tests.test_ALL_01_02_10_100_only_rough_intervals_allow_single_missing_uncertainty` | 业务断言失败 | 通过 |
| W5-04 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5Tests.test_exact_all_never_uses_the_rough_single_missing_tolerance` | 业务断言失败 | 通过 |
| W5-05 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5Tests.test_uncovered_words_are_explicitly_unevaluated_without_exceptions` | 业务断言失败 | 通过 |
| W5-06 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5Tests.test_disabled_range_preserves_objective_counts_without_threshold_claims` | 业务断言失败 | 通过 |
| W5-07 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5Tests.test_reported_count_alone_does_not_invent_range_ambiguity` | 业务断言失败 | 通过 |
| W5-08 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5Tests.test_MERGE_01_double_evaluated_retains_all_nine_conservative_results` | 业务断言失败 | 通过 |
| W5-09 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5Tests.test_MERGE_02_uncovered_or_absent_range_takes_each_actual_comparison_verdict` | 业务断言失败 | 通过 |
| W5-10 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5Tests.test_MERGE_03_04_05_06_independent_states_never_imply_support` | 业务断言失败 | 通过 |
| W5-11 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5Tests.test_missing_duplicate_and_invalid_population_never_enter_thresholds` | 业务断言失败 | 通过 |
| W5-12 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5Tests.test_RANGE_GATE_01_02_03_requires_each_independent_precondition` | 业务断言失败 | 通过 |
| W5-13 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5Tests.test_legacy_payload_fixture_covers_all_six_published_versions` | 通过：旧行为回归保护，不宣称新增行为 | 通过 |
| W5-14 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5Tests.test_versioned_range_prompts_preserve_saved_custom_values_and_legacy_catalog` | 业务断言失败 | 通过 |
| W5-15 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5Tests.test_old_thresholds_and_aggregate_payload_keep_their_original_behavior` | 通过：旧行为回归保护，不宣称新增行为 | 通过 |
| W5-16 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5DispatchTests.test_disabled_frozen_job_never_dispatches_scope_even_after_setting_changes` | 业务断言失败 | 通过 |
| W5-17 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5DispatchTests.test_enabled_job_uses_its_frozen_feature_after_runtime_setting_is_disabled` | 业务断言失败 | 通过 |
| W5-18 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5DispatchTests.test_old_published_rules_keep_dispatching_their_original_scope_work_when_new_switch_is_off` | 通过：旧行为回归保护，不宣称新增行为 | 通过 |
| W5-19 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5DispatchTests.test_QUANT_01_02_longest_words_and_outside_words_keep_separate_rule_states` | 业务断言失败 | 通过 |
| W5-20 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5RevisionTests.test_off_to_on_requires_new_revision_and_preserves_old_job_bytes` | 业务断言失败 | 通过 |
| W5-21 | M2要求W5.3/W5.4；修订兼容另见W3 | `tests.test_report_audit_m2_w5.W5RevisionTests.test_old_quantity_revision_to_new_rule_keeps_original_c_quantity_and_population` | 业务断言失败 | 通过 |

## 质量和速度的实际影响

质量：特定条件下必然发生——词表外内容没有比例结论，范围开关关闭时没有范围夸大结论；界面及 G04 明示未验证，不能包装成通过。粗区间和“少数”宽阈值仍可能漏掉细微失真；本项只验证机械逻辑，真实 C/B 原意判断质量未测。首次写作没有变更；六个旧协议的既有冻结结果保持逐字段相同。新版本 C/B 的默认提示词独立登记，已有自定义值不被覆盖。

速度：关闭时不会新增主观范围模型请求，真实派发入口的合成 collect 计数已断言为零，原意仍有派发；全部验证真实 HTTP、模型 token 均为零，不能当作线上耗时。启用后特定条件下必然发生——完整群体分片会增加 B 请求和等待；量词区间扫描也可能增加本地 CPU，增幅未测。未改变并发、额度和重试上限。

## 未验证与未处理

范围开关未启用，人工样本与阈值复核、启用批准和正式验收批准须分别取得。G04 尚未验证，不因离线门禁满足或任务 ended 而宣称通过。

旧版接口缺协议描述字段；版本化 C/B 提示词不在既有编辑目录中；旧 v1.3.5 数量修订的派生字段相等检查存在潜在兼容限制，未扩改旧路径。后者由静态检查发现，未完成旧规则专用重现；新 v1.3.6 的数量修订已单独覆盖。

生产关停宽限、recover_pending_target_audits 中途取消安全性、POSIX 断电持久性、长 Markdown/完整页面、真实 C/B 稳定性和正式质量对照仍未验证，详见总交接。
