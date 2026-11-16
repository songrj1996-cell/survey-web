# M1 批次 5：D2 身份核对前移

基线 `22b8af6bb1ef356ea0c376df78570a9e94592a2d`，专用分支 `codex/feature-postwrite-m1`，
工作树 `C:/Users/admin/.codex/worktrees/postwrite-m1/survey-web`。
用户已采用新的 R 编号写作提示词并同意继续 M1。仍保持零真实模型调用。

## 当前交付状态

已完成实现、入口集成测试及离线验证，准备独立提交。
用户于 2026-11-16 明确批准 survey_service.py 的批次 5/6 提示词选择增量；
本批已接通冻结 v1.3.4 的 v134 C/B 提示词，并逐版验证 v1.3.1–v1.3.3 仍保留原选择。
此前的 M1 每批自测通过后提交授权继续有效，不重复申请提交。
批次 6 在本批完成、通过自测并独立提交后开始。

## 版本及行为

- 新任务追加 `target-rules-v1.3.4` / `frozen-source-row-identities-v1`。
  已发布 v1.3.1–v1.3.3 契约内容不变，旧 v1.2 路径保持。
- C 逐位置登记称谓原文、标识体系、声明身份、真实绑定 ref、四种关系及全局 Unicode 码点位置。
  R 的数字等于冻结物理 `source_row`，表头为 1、首位受访者 R002；R6 与 R006 均按整数 6 核对。
  平台 P ID 只能通过冻结 player 的唯一 source_row 映射，不截取显示数字猜身份。
- 所有关系的编号不一致都保留 `identity_mismatches` 并随完整必要材料交 B。
  仅 attribution 的不一致直接生成独立 `source_identity` 结果，不自动赋高风险。
  collective 的多来源概括可接收；“根据”“相比”不能隐藏机械不一致。
- 原意支持和来源错配分别保存、分别呈现；B 的 supported 不擦除本地错引。
  新任务不再要求 B 返回 identity_checks；旧任务仍按原规则核对回执。
- 自定义 玩家3/#3 无冻结映射时只留下该条缺口，不猜行号、不退回独立正确兄弟条目。
  漏登记位置在首次派发前已有身份锚点；沿用批次 3 的纠正键和终身三次额度。
- 标题无业务判断时可用 coverage=no_claim 附身份登记及必要来源，保留完整标题语境，
  不编造业务观点。身份核对涉及原答，不能沿用“仅结构数字可空来源”的回执例外。
- 已保存身份登记及 Python 派生事实冻结；C 不能提交伪造平台事实，交 B 时再次比对登记。

## 本批文件清单

|文件|内容|
|---|---|
|app/schemas/report_audit.py|追加 v1.3.4 契约，保留旧定义|
|app/core/config.py|版本化 D2 C/B 默认提示词；属于原 M1 已提醒并批准的运行配置文件|
|app/services/survey_service.py|按冻结身份契约选择 v134 C/B 提示词；旧选择不变|
|app/storage/prompts.py|注册独立 v134 默认键，不覆盖旧键或管理员自定义|
|app/services/report_audit_registration.py|身份位置、字段、来源映射、机械事实及标题登记|
|app/services/report_audit_packing.py|冻结身份事实交 B、本地独立来源结果、新旧回执规则隔离|
|app/services/report_audit_jobs.py|身份缺口额度、接收后冻结与恢复保护|
|app/services/report_audit_results.py|身份任务须有指定来源；保留旧结构分类回执例外|
|static/js/features/report-postwrite-review.js|来源问题与原意结论并列、旧版本忽略未来字段|
|scripts/run_report_audit_offline_tests.py|B5 测试、实际父提交、三项变异、源码指纹及合成页面|
|tests/test_report_audit_m1_b5.py（新增）|D2 专用对抗、协调器及兼容测试|
|tests/test_report_audit_m1_frontend.js|增加 4 项前端测试，原断言不变|
|docs/report-audit-m1-b5.md（新增）|本交接记录与需求—测试对照表|

没有改动已有测试断言。批次 3、4 夹具继续固定到各自规则版本，不改成当前最新版本。

## 验证证据

最终完整证据：`.verification/postwrite-target-offline/validation/f97d9493/`。
前序专用证据 `21ff580d` 同样保留，计时引用其中实际父源码。
新测试共 26 项；实际父提交上 23 个不同方法因业务断言失败，3 项旧行为回归保护通过，
没有导入错误、语法错误或其他测试错误。父源码取自 Git archive，记录实际导入路径及源码哈希。

三处变异均仅在隔离副本，工作树未被临时改坏：

|变异|至少被哪些断言抓到|失败行数|
|---|---|---|
|按字符串比较 R006 与来源行 6|IDENTITY-02、四种关系的正确映射|5|
|background 不保存不一致|IDENTITY-01 background|1|
|自定义称谓缺映射时猜数字通过|IDENTITY-03 两种写法、换 C ID 额度保护|3|

浏览器证据：`3f371cdf/m1-b5-browser/browser-result.json`，18 项通过。
使用真实生产展示 JS 与 report 渲染入口，合成词法解析器；不是完整 Markdown 或真实长报告验收。
重点包含错引与原意支持并存、无自动高风险、emoji 后准确定位、正文不变及旧冻结版本展示。
静态服务仅绑定 127.0.0.1、仅服务合成目录，验收后已经停止。
浏览器页生成函数及生产 JS 与后续测试源码一致；新增测试方法导致测试文件整体哈希变化，
不把初次浏览器证据误称为最终测试文件整文件哈希一致。

最终完整回归 `f97d9493`：842 Python、136 Node 全部通过，分层、编译、父提交及三项变异、
源码验证期不变与隔离证据检查全部通过。真实业务 HTTP 0、真实数据读取尝试 0；
另有 2 次 HTTP 和 3 次数据访问负向探针均被拦截，单独计数。
实际生产保存入口的 v134 选择及所有旧规则选择分别测试通过。上述仍是合成回执验证。
机器可读对照表在同目录 `requirements-results.json`。

## 质量与速度影响

- 准确性/引用可靠性：可能因 C 的关系标签错误，产生多余本人错引，或需 B 解释集合/比较差异。
  四种关系正反例与独立来源结果已通过合成验证；真实模型下的错误率仍无法判断。
- 完整性/主题覆盖：严格字段和缺失映射会增加登记缺口，三次用尽后保留无法核对，不能宣称全查通过。
  有限字面发现覆盖 R、紧邻数字的玩家/编号/#、平台 P ID；其他自然语言或自定义称谓仍依赖 C 登记，
  本地扫描不等于任意称谓全覆盖。不会自动删改正文、重写报告或减少 A 的主题输入。
- 速度：本地字段和映射检查必然增加；C 字段及 B 身份事实增加输入，可能增加拆批、重试或超时。
  B 不再回填 identity_checks，但不能承诺总耗时下降或真实请求减少。
- 合成单次计时：1146 码点、60 条、12 份原答，60 条全部接收。
  当前验证约 0.2805 秒，create_job 约 0.7309 秒；实际父源码同正文约 0.2022 / 0.0531 秒。
  正文指纹一致。证据在 `982f1692/m1-b5-performance.json` 及
  `21ff580d/m1-b5-cases/parent/performance.json`。
  这是同机单次、小规模本地测量，不能外推真实模型耗时；没有顺手优化性能。
- 批次 4 已记录的大报告本地开销继续存在：其 250 条合成登记约 8.13 秒，建任务约 30.12 秒，
  父提交建任务约 18.38 秒；本批未将其当成已解决问题。

## 需求—测试对照表

|要求/出处|测试名|父提交|本批|
|---|---|---|---|
|IDENTITY-01；M1 所有关系保留不一致|`test_IDENTITY_01_all_relationships_keep_mismatch_and_only_attribution_is_direct_issue`|业务断言失败|通过|
|IDENTITY-02；R6/R006 整数相等|`test_IDENTITY_02_R6_and_R006_are_integer_equal_to_source_row_6`|业务断言失败|通过|
|M1 §2/5.3 D2；方案 §2|`test_direct_player_binding_mismatch_is_accepted_as_fact_instead_of_C_keyword_rejection`|业务断言失败|通过|
|IDENTITY-03；自定义称谓无映射|`test_IDENTITY_03_custom_missing_mapping_only_blocks_its_own_item`|业务断言失败|通过|
|M1 §2/5.3 D2；方案 §2|`test_collective_R3_and_two_sources_retains_fact_without_false_direct_issue`|业务断言失败|通过|
|M1 §2/5.3 D2；方案 §2|`test_two_named_people_bound_to_R7_keep_two_independent_source_issues`|业务断言失败|通过|
|M1 §2/5.3 D2；方案 §2|`test_comparison_words_do_not_hide_attribution_mismatch`|业务断言失败|通过|
|M1 §2/5.3 D2；方案 §2|`test_missing_identity_location_or_binding_is_an_item_local_gap`|业务断言失败|通过|
|M1 §2/5.3 D2；方案 §2|`test_wholly_omitted_identity_is_not_hidden_by_automatic_R_numeric_class`|业务断言失败|通过|
|M1 §2/5.3 D2；方案 §2|`test_identity_span_uses_unicode_codepoints_after_emoji`|业务断言失败|通过|
|M1 §2/5.3 D2；方案 §2|`test_all_relationships_with_matching_source_have_no_mismatch`|业务断言失败|通过|
|M1 §2/5.3 D2；方案 §2|`test_platform_player_mapping_uses_frozen_source_row_instead_of_display_digits`|业务断言失败|通过|
|M1 §2/5.3 D2；方案 §2|`test_no_claim_heading_identity_has_own_container_and_full_B_context`|业务断言失败|通过|
|M1 §2/5.3 D2；方案 §2|`test_identity_ids_cannot_collide_with_numeric_ids_or_repeat_one_position`|业务断言失败|通过|
|M1 §2/5.3 D2；方案 §2|`test_C_cannot_forge_or_erase_platform_identity_facts`|业务断言失败|通过|
|M1 §2/5.3 D2；方案 §2|`test_identity_binding_must_be_a_real_source_of_this_item`|业务断言失败|通过|
|M1 §2/5.3 D2；方案 §2|`test_B_admission_refuses_rewritten_identity_facts`|业务断言失败|通过|
|旧冻结契约只读兼容|`test_old_contract_ignores_future_identity_fields_on_structural_classification`|通过：既有行为回归保护|通过|
|旧冻结契约只读兼容|`test_published_v133_requests_and_task_bytes_match_actual_parent`|通过：既有行为回归保护|通过|
|M1 §2/5.3 D2；方案 §2|`test_B_receipt_no_longer_requires_model_identity_checks_and_keeps_meaning_separate`|业务断言失败|通过|
|M1 §2/5.3 D2；方案 §2|`test_coordinator_persists_source_identity_even_with_supported_B_and_never_returns_to_C`|业务断言失败|通过|
|D2 字段失败只影响该条；REG-ITEM-02|`test_identity_mapping_failure_keeps_quota_when_C_changes_item_id`|业务断言失败|通过|
|M1 §2/5.3 D2；方案 §2|`test_derived_identity_facts_are_frozen_with_the_B_task`|业务断言失败|通过|
|M1 §2/5.3 D2；方案 §2|`test_versioned_identity_defaults_do_not_overwrite_legacy_or_custom_prompts`|业务断言失败|通过|

|M1 入口集成；本轮增量授权|`test_production_entry_selects_v134_prompts_from_frozen_identity_contract`|业务断言失败|通过|
|旧入口逐版保护|`test_production_entry_preserves_all_older_frozen_prompt_selections`|通过：既有行为回归保护|通过|

## 未解决与边界

1. 本批新增规则仅离线自测通过，仍须 Claude 复验，不构成合入或上线授权。
2. 本批 C/B 全为离线合成回执，真实模型对新增字段的接收率、归属判断质量、耗时和成本未验证。
3. 不合入、不推送、不部署、不操作真实 data/；没有新增依赖、真实服务启动或真实模型调用。
4. 阶段 1 回执沿用的关停生产配置、协调器取消安全等未验证项仍保持原状态，不在本批扩修。

结论：本批离线自测通过，按既有授权独立提交交 Claude 复验；生产 GO/NO-GO 仍为 NO-GO。
