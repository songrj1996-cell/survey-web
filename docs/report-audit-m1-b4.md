# M1 批次 4：D1 数字与量词分类

基线为 `520159583516fc5c08d28b283623b975770db517`。沿用专用分支
`codex/feature-postwrite-m1`、工作树 `C:/Users/admin/.codex/worktrees/postwrite-m1/survey-web`。
本地 main 核对为 `c19b050ac1303d02608f75bc65e1d41f1a9e94d4`；没有同步、合入、推送或部署。
用户已批准 M1 文件与各批自测通过后独立提交，已批准 O1 口径和两项文件增量；
2026-11-16 用户采用编号提示词后同意继续。没有增加任何真实模型调用授权。

## 2026-11-17 复验归属更正

Claude 的 M1 批次 4–6 回执确认：B1（数字/量词分类的 span 类型错误使整步登记崩溃）
由本批提交 `22b8af6` 新增的碰撞计数引入，批次 5、6 继承；不是 M1 之前的遗留。
原有 816 项离线测试未覆盖此错误输入，不能据此宣称 B1 已被验证。
后续 T1–T3 独立补修见 `docs/report-audit-m1-review-fixes.md`，其结果及 Claude 再复验结论分别记录。

## 行为及版本边界

新冻结任务使用 `target-rules-v1.3.3` / `literal-classification-v1`。
v1.2、v1.3.1、v1.3.2 的契约、冻结任务、提示词、登记和计算路径保持原样。
原始数字锚点仍以正文哈希、全局码点起止、登记类型、固定正文块 ID 构成同一个键，
没有改动批次 3 的纠正键、独立交付证明或终身三次额度。

- Python 先发现数字、量词与单位；C 必须明确逐位置分类及绑定，不能只覆盖原句或比较数值。
- R 编号由平台固定为身份编号；普通 R 编号不占数字纠正额度，跟随的“玩家”不算单位。
  `#6`、`玩家6`、`编号6`、`P00006` 没有自动豁免。“共 R006 人”仍须登记原因并交 B。
- 受访者人数、比例、分母分别绑定存在的数量条目、类别、群体和数值角色。
  本父批次的 C 局部编号与跨父批次的平台身份区分处理；不会用另一批同名 C1 代替。
- 非受访者类命中单位须有原因；other 必须解释。完整原句、分类、原因、单位事实及材料随 B 任务保存。
- B 逐个返回 classification_checks。分类错误保存为有效问题，不回流 C；不自动指定高风险。
- 每个数字位置只能有一条分类，包含跨条目重复；失败只拒收有关条目，独立兄弟条目仍保存。
- 已接收条目、类别/群体定义和交付证明保持固定；纠正改名时数量绑定一起映射回原内部身份。
- 表外量词保留原文和 `rule_not_covered` 标记，界面显示“范围规则未覆盖”。
  本批没有启用 D4 阈值或范围开关，也不把有限字面表宣传成中文量词全覆盖。

## 检查点 A 的 O1 答复

| 内容 | 处理与收口 | 额度 |
|---|---|---|
| 标题、章节序号“一、”“3. 方法” | C 可保持 coverage=no_claim，同时附数字分类；other 写结构原因并交 B，不编造业务观点 | 首次 C 计 1 次，合格关闭 |
| 一般、一直、一定、统一 | 新版明确排除这些固定词内的非数字用法；同句其他数字继续发现 | 排除部分 0 次 |
| 第一 | 保留数字位置，由 C 说明结构或排名用途，交 B | 最多 3 次 |
| R006/R6 | Python 固定 identity_number，身份真实性留给 D2；人/名/位误用不豁免 | 正常编号 0 次；误用位置另计 |
| q1/r5 | 其中数字分别由 C 分类为 other 并解释引用标记用途；原引用真实性仍走来源核对 | 首次计 1 次，最多 3 次 |
| 14/46提到、标题中的23人或90% | 逐个分类和绑定；不能用 no_claim 或一个观点条目代替完整分类 | 最多 3 次 |

无业务观点的 coverage 分类，由平台装入显式 `classification_only` 条目承载独立交付、额度和 B 结果。
该条目的核对对象是片段在完整原句中的分类，原句完整放在 classification_sentence / report_context，
不是新增业务结论。仅依据正文的结构分类允许空玩家来源，普通事实支持仍要求指定原答。

中文字面语法已按批准转为版本化产品规则：阿拉伯/全角数字、小数、百分数、约定中文数词最大连续片段。
仅排除已确认的四个固定词；“第一”等不作临时语义豁免。单位表和主次触发词表内容未收窄。

## 文件与批准范围

| 文件 | 修改内容 |
|---|---|
| app/schemas/report_audit.py | 追加 v1.3.3 契约及新版选择，旧定义不原地改写 |
| app/core/config.py | 新增版本化 C/B 默认文本；部署敏感，但没有部署、重启或改环境值 |
| app/storage/prompts.py | 登记新默认值，保留旧目录与自定义内容 |
| app/services/survey_service.py | 已批准增量：按冻结规则选择 C/B 新版本，不改 A |
| app/services/report_audit_registration.py | 字面清单、分类及绑定、独立标题分类、跨条目重复检查 |
| app/services/report_audit_packing.py | 仅新版替换语义豁免，分类事实及完整原句交 B |
| app/services/report_audit_jobs.py | 分类缺口与原额度衔接、交付证明、改名关联与冻结保护 |
| app/services/report_audit_results.py | 接收 B 分类核对和有效分类错误，普通事实不放宽 |
| static/js/features/report-postwrite-review.js | 表外量词提示，仅新契约启用 |
| tests/test_report_audit_m1_b3.py | 已批准增量：夹具固定 v1.3.2，全部原断言保留 |
| tests/test_report_audit_m1_b4.py | 新增 D1 探针、O1、持久额度、材料保护、父提交对照及 DOM 页 |
| tests/test_report_audit_m1_frontend.js | 追加新量词与 B 分类问题展示，既有断言不变 |
| scripts/run_report_audit_offline_tests.py | 新套件、父提交及变异副本、证据索引；不放开 HTTP 或 data/ |
| docs/report-audit-m1-b4.md | 本交接及需求—测试对照 |

原豁免函数仍供旧契约使用；新契约准入不再调用它们。没有删除保护旧行为的测试或放宽其断言。
本批唯一既有夹具变化：`target_rule_contract(version)` → `target_rule_contract(version or "target-rules-v1.3.2")`，
使批次 3 测试不随当前版本升级；这是已批准的固定基线，不改变原断言。

## 验证与影响

完整验证命令：

```text
python -B scripts/run_report_audit_offline_tests.py --suite related --checks --frontend --m1-evidence 4
```

定向验证已通过 70 项本批测试，以及相关隔离/集成保护。最终完整结果、父提交逐测试结果和变异证据
见交付时的证据目录。父提交使用 git archive 5201595 的真实源码和同一份新测试；
导入/语法失败不作为新行为证据。旧协议字节对照基线改为上一批提交。

指定三处变异：把 R 豁免扩大到 #、去掉非受访者单位原因检查、允许同位置重复分类；均仅在隔离副本中执行。
另补回执建议的独立改写防御、交付证明/清单哈希及 original_span 回归保护，父提交通过的项会明确标注。

质量：字面误识别、C 错分或 B 错判仍可能造成缺口或错误结论；新检查不重写正文，完整材料及分类均可追溯。
已用正确、漏分类、错绑定、错误分类四组数字探针及标题含真实人数等反例验证机械行为。
真实 C/B 的稳定性、报告准确性、信息完整性、主题覆盖及引用可靠性没有真实模型验收，本批仍 NO-GO。

速度：字段和 B 必核材料必然增加，纠正、容量与超时风险可能增加，不能承诺净提速。
单机单次合成测量（14,006 字、251 块、250 条 C、6 条来源）：新版清单约 0.060 秒、逐条校验约 8.13 秒、
create_job 约 30.12 秒；父提交同正文清单约 0.036 秒、create_job 约 18.38 秒。
空条目任务的 _guard 新版三次约 0.0023–0.0028 秒，父提交约 0.0020–0.0032 秒。
建任务耗时增加是本次观察到的成本；来源量较小、仅单次测量，不能外推线上总耗时或完整材料下的 guard 成本。
按批准仅计时，没有顺手优化。真实六稿只读清单探针耗时约 0.046–0.090 秒，全部余留数字键与原锚点一致。

未实施批次 7 以后内容；未改 A 首次写作、任何词表内容、范围阈值或功能开关。
生产关停宽限、恢复中途取消、断电持久性、长 Markdown DOM 性能等既有未验证项继续保留。
本批浏览器使用合成纯文本 lexer，不能代替真实长 Markdown 验收。

## 最终结果与需求—测试对照

最终完整运行：`.verification/postwrite-target-offline/validation/82b0a65d`；Python **816/816**，Node **132/132**，边界、编译、源码及隔离证据检查全部通过。真实模型 HTTP 0、真实 data/ 读取 0。故意失败的网络/数据负控制另列，未混为实际调用。

同一 70 项测试在真实父提交上：63 个测试方法出现业务断言失败，7 项既有行为回归通过；导入、语法及其他执行错误为 0。subTest 失败行数与方法数分开，逐项见 requirements-results.json。三处变异分别抓到 1、3、1 个测试失败。

真实 DOM **13/13**：`.verification/postwrite-target-offline/validation/b74b0e46/m1-b4-browser/recheck/browser-result.json`，生产前端源码指纹与最终运行一致；静态服务已停止。原 DOM 缺 body_hash 的失败保存在上级 browser-result-initial.json，早期测试及中止运行也保留，不冒充通过。后续新增兼容性用例未改变已验收的页面生成函数或前端代码。

首次性能证据：`.verification/postwrite-target-offline/validation/4d7adae5/m1-b4-performance.json`；父提交同文计时：`.verification/postwrite-target-offline/validation/67b6cde7/m1-b4-parent-performance.json`。均独立隔离、零模型调用。后续仅补兼容性门禁，未进行性能优化；以上单次测量不作为速度保证。最终源码与提交读回见 delivery-readback.json、提交后生成的 commit-readback.json。

|要求|测试名（NumericTests）|父提交实测|本批实测|
|---|---|---|---|
|M1§2/5.3 D1及兼容性|`test_14_over_46_requires_both_positions_and_never_uses_equal_value_coverage`|业务断言失败|通过|
|M1§2/5.3 D1及兼容性|`test_D1_missing_literal_keeps_three_attempts_after_real_process_reload`|通过：既有行为回归保护|通过|
|NUM-OTHER-01|`test_NUM_OTHER_01_requires_reason_even_without_unit`|业务断言失败|通过|
|NUM-UNIT-01|`test_NUM_UNIT_01_reason_required_only_rejects_offending_item`|业务断言失败|通过|
|O1|`test_O1_no_claim_heading_classifications_finish_without_business_claims`|业务断言失败|通过|
|M1§2/5.3 D1及兼容性|`test_R_automatic_identity_spends_no_numeric_correction_attempt`|业务断言失败|通过|
|M1§2/5.3 D1及兼容性|`test_R_number_followed_by_people_still_requires_a_reason_and_B_review`|业务断言失败|通过|
|M1§2/5.3 D1及兼容性|`test_accepted_id_and_position_guards_have_independent_failure_reasons`|通过：既有行为回归保护|通过|
|M1§2/5.3 D1及兼容性|`test_chinese_and_fullwidth_claim_values_must_match_the_bound_declaration`|业务断言失败|通过|
|M1§2/5.3 D1及兼容性|`test_corrected_quantity_alias_preserves_binding_and_lifetime_key`|业务断言失败|通过|
|M1§2/5.3 D1及兼容性|`test_cross_parent_quantity_names_require_explicit_platform_identity`|业务断言失败|通过|
|M1§2/5.3 D1及兼容性|`test_delivery_proof_and_manifest_hash_guards_are_independently_protected`|通过：既有行为回归保护|通过|
|M1§2/5.3 D1及兼容性|`test_duplicate_position_in_separate_items_rejects_both_classifications`|业务断言失败|通过|
|M1§2/5.3 D1及兼容性|`test_equal_values_cannot_bind_to_another_category_or_population`|业务断言失败|通过|
|M1§2/5.3 D1及兼容性|`test_frozen_category_and_population_definitions_cannot_be_changed`|业务断言失败|通过|
|M1§2/5.3 D1及兼容性|`test_legacy_optional_classification_metadata_does_not_activate_new_rules`|通过：既有行为回归保护|通过|
|M1§2/5.3 D1及兼容性|`test_literal_grammar_excludes_fixed_words_but_keeps_first_and_fullwidth`|业务断言失败|通过|
|M1§2/5.3 D1及兼容性|`test_metadata_count_is_bound_to_its_declared_metadata_field`|业务断言失败|通过|
|M1§2/5.3 D1及兼容性|`test_missing_quantifier_is_not_hidden_by_numeric_completeness`|业务断言失败|通过|
|执行单§7数字探针1／correct|`test_numeric_probe_01_correct`|业务断言失败|通过|
|执行单§7数字探针1／misclassification|`test_numeric_probe_01_misclassification`|业务断言失败|通过|
|执行单§7数字探针1／missing|`test_numeric_probe_01_missing`|业务断言失败|通过|
|执行单§7数字探针1／wrong_binding|`test_numeric_probe_01_wrong_binding`|业务断言失败|通过|
|执行单§7数字探针2／correct|`test_numeric_probe_02_correct`|业务断言失败|通过|
|执行单§7数字探针2／misclassification|`test_numeric_probe_02_misclassification`|业务断言失败|通过|
|执行单§7数字探针2／missing|`test_numeric_probe_02_missing`|业务断言失败|通过|
|执行单§7数字探针2／wrong_binding|`test_numeric_probe_02_wrong_binding`|业务断言失败|通过|
|执行单§7数字探针3／correct|`test_numeric_probe_03_correct`|业务断言失败|通过|
|执行单§7数字探针3／misclassification|`test_numeric_probe_03_misclassification`|业务断言失败|通过|
|执行单§7数字探针3／missing|`test_numeric_probe_03_missing`|业务断言失败|通过|
|执行单§7数字探针3／wrong_binding|`test_numeric_probe_03_wrong_binding`|业务断言失败|通过|
|执行单§7数字探针4／correct|`test_numeric_probe_04_correct`|业务断言失败|通过|
|执行单§7数字探针4／misclassification|`test_numeric_probe_04_misclassification`|业务断言失败|通过|
|执行单§7数字探针4／missing|`test_numeric_probe_04_missing`|业务断言失败|通过|
|执行单§7数字探针4／wrong_binding|`test_numeric_probe_04_wrong_binding`|业务断言失败|通过|
|执行单§7数字探针5／correct|`test_numeric_probe_05_correct`|业务断言失败|通过|
|执行单§7数字探针5／misclassification|`test_numeric_probe_05_misclassification`|业务断言失败|通过|
|执行单§7数字探针5／missing|`test_numeric_probe_05_missing`|业务断言失败|通过|
|执行单§7数字探针5／wrong_binding|`test_numeric_probe_05_wrong_binding`|业务断言失败|通过|
|执行单§7数字探针6／correct|`test_numeric_probe_06_correct`|业务断言失败|通过|
|执行单§7数字探针6／misclassification|`test_numeric_probe_06_misclassification`|业务断言失败|通过|
|执行单§7数字探针6／missing|`test_numeric_probe_06_missing`|业务断言失败|通过|
|执行单§7数字探针6／wrong_binding|`test_numeric_probe_06_wrong_binding`|业务断言失败|通过|
|执行单§7数字探针7／correct|`test_numeric_probe_07_correct`|业务断言失败|通过|
|执行单§7数字探针7／misclassification|`test_numeric_probe_07_misclassification`|业务断言失败|通过|
|执行单§7数字探针7／missing|`test_numeric_probe_07_missing`|业务断言失败|通过|
|执行单§7数字探针7／wrong_binding|`test_numeric_probe_07_wrong_binding`|业务断言失败|通过|
|执行单§7数字探针8／correct|`test_numeric_probe_08_correct`|业务断言失败|通过|
|执行单§7数字探针8／misclassification|`test_numeric_probe_08_misclassification`|业务断言失败|通过|
|执行单§7数字探针8／missing|`test_numeric_probe_08_missing`|业务断言失败|通过|
|执行单§7数字探针8／wrong_binding|`test_numeric_probe_08_wrong_binding`|业务断言失败|通过|
|执行单§7数字探针9／correct|`test_numeric_probe_09_correct`|业务断言失败|通过|
|执行单§7数字探针9／misclassification|`test_numeric_probe_09_misclassification`|业务断言失败|通过|
|执行单§7数字探针9／missing|`test_numeric_probe_09_missing`|业务断言失败|通过|
|执行单§7数字探针9／wrong_binding|`test_numeric_probe_09_wrong_binding`|业务断言失败|通过|
|执行单§7数字探针10／correct|`test_numeric_probe_10_correct`|业务断言失败|通过|
|执行单§7数字探针10／misclassification|`test_numeric_probe_10_misclassification`|业务断言失败|通过|
|执行单§7数字探针10／missing|`test_numeric_probe_10_missing`|业务断言失败|通过|
|执行单§7数字探针10／wrong_binding|`test_numeric_probe_10_wrong_binding`|业务断言失败|通过|
|执行单§7数字探针11／correct|`test_numeric_probe_11_correct`|业务断言失败|通过|
|执行单§7数字探针11／misclassification|`test_numeric_probe_11_misclassification`|业务断言失败|通过|
|执行单§7数字探针11／missing|`test_numeric_probe_11_missing`|业务断言失败|通过|
|执行单§7数字探针11／wrong_binding|`test_numeric_probe_11_wrong_binding`|业务断言失败|通过|
|M1§2/5.3 D1及兼容性|`test_old_contract_keeps_unclassified_numeric_receipts_unchanged`|通过：既有行为回归保护|通过|
|M1§2/5.3 D1及兼容性|`test_one_position_cannot_have_two_categories`|业务断言失败|通过|
|M1§2/5.3 D1及兼容性|`test_original_span_restricts_repeated_sentence_candidate`|通过：既有行为回归保护|通过|
|M1§2/5.3 D1及兼容性|`test_quantifier_binding_and_unlisted_expression_are_preserved`|业务断言失败|通过|
|M1§2/5.3 D1及兼容性|`test_real_counts_in_heading_are_not_exempted`|业务断言失败|通过|
|M1§2/5.3 D1及兼容性|`test_scope_results_do_not_require_meaning_classification_receipts`|通过：既有行为回归保护|通过|
|M1§2/5.3 D1及兼容性|`test_strict_R_unit_exemption_does_not_extend_to_custom_ids_or_people`|业务断言失败|通过|
