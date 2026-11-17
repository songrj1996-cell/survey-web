# M1 批次 6：D3 主次措辞与里程碑交接

基线 `2a984db1a96f0577b738b6f094e3ce743022dce2`。
专用分支 `codex/feature-postwrite-m1`，工作树 `C:/Users/admin/.codex/worktrees/postwrite-m1/survey-web`。
沿用 M1 批次 3–6、每批自测通过后单独提交的批准；用户本轮明确批准
survey_service.py 的批次 5/6 提示词选择增量。没有扩大真实调用、合入、推送或部署授权。

## 行为与边界

- 新任务使用追加的 `target-rules-v1.3.5` / `ranking-classification-v1`，生产保存入口选择 v135 C/B 默认键。
  v1.2、v1.3.1–v1.3.4 继续按冻结版本执行，不升级旧任务或重写旧结果。
- 主次词表仍是 `ranking-mentions-v1.3.1`：极值/排名、主次、群体比较三组全部保留；
  最近、最后、最终、最初仍机械排除。按最长字面匹配保留一次非重叠命中；“最主要原因”记一次。
  数量范围词“多数/大多数/绝大多数”不在 D3 再造排名命中。
- 每个命中有独立全局 Unicode 码点位置及唯一分类。漏登记、重复、类型错误、材料缺口只影响相关条目，
  独立正确兄弟条目先保存；沿用原始正文块、纠正键、交付证明及终身三次额度。
- `non_group_usage` 必须解释用途；游戏极值、功能名称、建议同样交 B 核对分类。
  无业务事实的建议可用 no_claim 覆盖附分类，保留完整原句，不编造业务观点，不让 B 评价建议优劣。
- `group_ranking` 必须列明确比较对象及比较集合，集合至少两个对象。
  每个集合对象有完整群体、必要题目及全部合格原答，不能只交几个支持者。
  Python 按冻结问卷展开群体与筛选，保存 players、population_size、完整 refs；机械完整不等于主次成立。
- comparison_populations 的 population_id 表示题目、群体、模式及筛选的完整口径。
  同一题目内的原因比较可复用同一母体；题目/筛选不同不能共享同一个 ID 或分母。
  比较材料同时包含筛选题原答，B 可看到每侧具体口径和自己的完整来源。
- B 接收完整主次记录及 classification_review，逐个返回分类复核。
  真正群体主次被误分为 non_group_usage 时可保存 issue；群体主次实际是否成立也由 B 按完整材料判断。
  近并列保留真实歧义，不把字段齐全当通过；有效 B 问题不回流 C 修分类。
- 引号、“玩家认为”、引文外作者概括均不豁免。明确单人引文须有完整引文范围、原答与本人身份登记；
  不能缩短为一个触发词，不能仅凭引号判断支持。Python 已存来源错配不被原意支持覆盖。
- 新协议不再执行旧 scope_text 关键词门禁；旧契约的兼容分支保留，避免破坏旧任务字节基线。
  本批没有启用 D4 范围阈值，也没有新增主次专用模型或自动改写正文。

## 字段说明

每个 ranking_mentions 记录的必要字段：mention_id、span、text、category、reason、source_refs。

|分类/情况|附加登记|
|---|---|
|group_ranking|comparison_targets、comparison_set、comparison_populations|
|每个比较群体|target、population_id、question_keys、population=all/answered、mode=subjective/objective、group=null 或客观筛选、source_refs|
|明确单人引文|quote.span、quote.text、quote.source_refs、quote.speaker_identity_mention_id；指向 D2 attribution 身份记录|
|non_group_usage|原因必须非空；不强制比较对象，完整原句及必要来源仍交 B|

## 本批改动文件

|文件|内容|
|---|---|
|app/schemas/report_audit.py|追加 v1.3.5 冻结契约，旧表与旧版本不变|
|app/core/config.py|独立 v135 C/B 提示词，完整比较材料与引文规则；沿用 M1 对运行配置文件的批准|
|app/storage/prompts.py|注册 v135 默认键，保留历史键和人工自定义|
|app/services/survey_service.py|按冻结主次契约选择 v135；本轮已明确批准增量|
|app/services/report_audit_registration.py|主次位置、覆盖、分类、完整群体、跨条目口径、引文及条目隔离|
|app/services/report_audit_packing.py|冻结主次记录并交 B，新协议跳过旧关键词门禁|
|app/services/report_audit_jobs.py|主次登记与材料冻结，复用原纠正键/额度路径|
|app/services/report_audit_results.py|涉及群体/引文的支持结果须有指定来源，保留旧结构分类例外|
|static/js/features/report-postwrite-review.js|v135 继承 D1 范围未覆盖提醒与 D2 独立来源问题|
|scripts/run_report_audit_offline_tests.py|本批、父提交、三处变异、父版本 Node 对照及证据|
|tests/test_report_audit_m1_b6.py（新增）|主次门禁、回执、协调器、入口及兼容测试|
|tests/test_report_audit_m1_frontend.js|增加 3 项 v135 展示保护，旧断言不变|
|docs/report-audit-m1-b6.md（新增）|本批与 M1 交接、影响与需求—测试对照|

## 验证说明

全部通过已批准的离线运行器，DATA_DIR 在本次 validation/<runID>/sandbox/data 内；
不启动应用、不导入 app.main。真实 HTTP 与真实数据读取为 0；负向探针单独统计且全部拦截。
Python 审计钩子和 HTTPX 拦截不是操作系统沙箱，Node 仅运行固定、已审阅的合成测试。

浏览器：`f5c7f873/m1-b6-browser/browser-result.json`，23 项通过。
使用真实生产展示 JS 和 report 渲染入口、合成词法解析器，不等同于真实长 Markdown 验收。
只绑定 127.0.0.1 的静态合成目录服务已停止。前端生产 JS 指纹为
`23781b5f88b8b737b6f9f2a01c5edac15b54cc7a7d24bab6d61d91b40c53d646`。
浏览器生成函数 AST 与最终测试一致；后续增加 Python 测试不冒称测试整文件指纹仍相同。

初次 `0457938a` 的测试因读取了错误的协调器状态位置而失败，已改为实际 job_view 状态断言；
失败证据完整保留，不算最终通过。后续中间验证同样保留，最终证据以下表实际记录为准。

## 既有断言与兼容

没有修改已有测试断言。原 test_nonnumeric_wording_does_not_invent_a_respondent_quantity_task
走历史默认契约，是旧行为保护；不能把旧协议断言改成新规则。
本批 RANK-01 保留单人/游戏用法对照，RANK-02/03/05 则对作者群体概括建立新版本检查。
v1.2 字节/阶段/计算输入沿用基线方法，v1.3.3 与 v1.3.4 均显式和实际父源码比较。

## 报告质量与生成速度

|维度|实际结果及限制|
|---|---|
|准确性、引用可靠性|有限字面表可能漏同义表达，C 仍可能错分群体/非群体；全部命中及理由交 B 降低静默略过风险。合成反例通过，真实 C/B 错误率未测，不能承诺质量提升幅度。|
|信息完整性、主题覆盖|不删正文、不改 A 的写作输入或模型。严格字段与完整群体要求可能使更多条目留下缺口；三次用尽仍明确无法核对，不能声称全部已核。|
|本地开销|单次合成测算 1086 码点、60 条群体主次、18 份原答，60 条全部接收；本批验证约 0.2949 秒、create_job 0.0525 秒，实际父源码约 0.1660 / 0.0430 秒。正文指纹相同；不是基准压测或真实模型耗时。|
|模型输入与耗时|C 分类及 B 的主次记录、完整比较材料必然增加；特定条件下增加拆批、有限纠正、等待及超时风险。不新增独立模型阶段；不能承诺总请求或耗时下降。|

计时证据：`5724e885/m1-b6-performance.json` 和 `f5c7f873/m1-b6-cases/parent/performance.json`。
批次 4 留存大报告本地开销仍在：250 条 C 登记约 8.13 秒、建任务约 30.12 秒，
实际父提交建任务约 18.38 秒；本里程碑没有顺手实施性能优化。

## 未处理问题与未验证项

- **B1：批次 4 引入的数字/量词类型错误处理问题，本批 6 未扩修**：numeric_mentions 或 quantifier_mentions 的 span 写成字符串时，
  父提交 2a984db 的逐位置碰撞计数会抛 AttributeError，未进入单条失败处理。
  已在实际父源码、合成输入、离线守卫下复现；证据
  `f5c7f873/m1-b6-cases/parent/existing-numeric-span-diagnostic.json`，原父文件第 1287 行。
  本批只保护新增 ranking/quote 类型错误，不改变已批准范围外的数字处理。
  **2026-11-17 归属更正**：在父提交 `2a984db` 上复现只证明其继承该问题；
  Claude 核对 Git 差异确认碰撞计数由 `22b8af6`（批次 4）新增，不是 M1 之前的遗留。
  后续独立 T1–T3 补修见 `docs/report-audit-m1-review-fixes.md`，本批历史提交及原始诊断证据不改写。
- 真实 C/B 接收新增字段的稳定性、真实报告语义质量、端到端耗时、token 与费用均未验证。
- 浏览器仅合成页；大 Markdown、真实接口和生产配置未作实际验收。
- 阶段 1 回执沿用的关停生产配置、恢复协调器取消安全及其余未验证项仍保留，未在 M1 扩修。
- 未合入、未推送、未部署、未操作真实 data/、未新增依赖，零真实模型调用。

## M1 交接入口

|批次|提交/文件清单与逐项测试|
|---|---|
|3|520159583516fc5c08d28b283623b975770db517；已由 Claude 通过检查点 A|
|4|22b8af6bb1ef356ea0c376df78570a9e94592a2d；docs/report-audit-m1-b4.md|
|5|2a984db1a96f0577b738b6f094e3ce743022dce2；docs/report-audit-m1-b5.md|
|6|本独立提交；本文件及最终证据目录 commit-readback.json|

批次 4–6 完成后一起交 Claude 复验，未进入批次 7 及以后。
工程离线自测通过不构成合入或上线许可，整体生产判断仍为 NO-GO。

## 最终结果与需求—测试对照

最终证据：`.verification/postwrite-target-offline/validation/9e60834b/`。
875 项 Python、139 项 Node 全部通过；分层、app/变更源码编译、验证期源码不变及隔离证据检查通过。
33 项 B6 专用测试在真实父提交上：31 个不同方法因业务断言失败，2 个旧行为回归保护通过，错误数 0。
两个回归保护分别证明已有 B 问题终结不回流，以及旧 v1.3.4 请求、阶段哈希及实际计算输入哈希不变。

三项规定变异只在隔离副本运行：关闭时间词排除、丢掉非群体分类的 B 交付、豁免引号内命中。
均被业务断言捕获，错误数 0。实际变异位置、前后文本及逐项失败见同目录
m1-b6-cases/<case>/mutation.json、result.json、tests.log。
父版本同一份新 Node 测试也实际执行：新增 3 项中 2 项失败，B 风险展示 1 项为已有行为保护并通过。
不是仅因未知版本、导入或语法错误而失败。

中间证据 33e0a03e 的新门禁测试在父源码上因旧门禁拒收而表现为 ValueError 测试错误，
最终改为明确的业务断言，并收紧证据门禁：父提交及每项变异存在测试错误就不算通过。
该中间轮未作为最终父版本证据；源码和日志保留，不覆盖或删除。

旧关键词条件在新 v135 路径已停用；旧兼容分支仍保留原行为，未物理全删。
v133/v134 已允许显式登记表外 scope_text，旧条件仍可能触发；全删会改变冻结任务准入。
`test_new_ranking_records_replace_keyword_gate_but_old_scope_admission_is_preserved` 实际断言该版本差异。

真实模型请求、真实业务 HTTP、真实数据读取均为 0。故意发起的 2 次 HTTP、3 次数据读取
负向探针均被拦截并单独计数；不混记为真实业务请求。

|要求/出处|测试名（tests/test_report_audit_m1_b6.py）|父提交|本批|
|---|---|---|---|
|RANK-01；方案 §3.3|`test_RANK_01_non_group_values_names_and_suggestions_reach_B_without_comparison`|业务断言失败|通过|
|RANK-02；方案 §3.3|`test_RANK_02_only_supporting_cases_rejects_only_the_ranking_item`|业务断言失败|通过|
|RANK-02；方案 §3.3|`test_RANK_02_missing_comparison_targets_set_or_population_has_local_gap`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_full_group_material_and_comparison_set_are_frozen_in_B`|业务断言失败|通过|
|RANK-03；方案 §3.3|`test_RANK_03_wrong_non_group_classification_is_saved_as_a_B_issue`|业务断言失败|通过|
|RANK-04；方案 §3.3|`test_RANK_04_duplicate_and_omitted_hit_fail_without_rejecting_siblings`|业务断言失败|通过|
|RANK-04；方案 §3.3|`test_RANK_04_fixed_time_words_exclude_only_their_own_hits`|业务断言失败|通过|
|RANK-05；方案 §3.3|`test_RANK_05_quotes_player_opinions_and_author_synthesis_are_never_exempt`|业务断言失败|通过|
|RANK-06；方案 §3.3|`test_RANK_06_single_player_quote_delivers_complete_quote_source_and_attribution`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_single_player_quoted_hit_without_quote_source_or_speaker_is_a_gap`|业务断言失败|通过|
|RANK-06；方案 §3.3|`test_RANK_06_near_ties_remain_B_ambiguity_with_all_material`|业务断言失败|通过|
|RANK-06；方案 §3.3|`test_RANK_06_different_populations_cannot_share_a_denominator`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_distinct_population_ids_deliver_each_groups_own_material_and_filter`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_non_group_reason_or_ranking_array_cannot_be_omitted`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_invalid_ranking_position_or_cross_field_id_is_not_accepted`|业务断言失败|通过|
|REG-ITEM-02；主次位置终身额度|`test_wholly_omitted_ranking_gets_a_persistent_position_budget`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_no_claim_suggestion_can_register_classification_without_invented_claim`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_group_classification_only_cannot_claim_support_without_material_refs`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_B_must_cover_every_ranking_classification_and_cannot_hide_an_error_as_support`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_B_classification_issue_is_terminal_and_never_sent_back_to_C`|通过：既有终结/不回流行为回归保护|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_accepted_ranking_material_is_frozen`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_quote_cannot_shrink_to_only_the_trigger_word`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_malformed_quote_location_only_rejects_its_item`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_malformed_ranking_span_and_population_do_not_reject_valid_siblings`|业务断言失败|通过|
|REG-ITEM-02；主次位置终身额度|`test_ranking_failure_cannot_reset_its_quota_by_changing_C_ids`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_production_entry_selects_v135_and_does_not_reinterpret_v134`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_tables_are_unchanged_and_versioned_defaults_do_not_replace_custom_values`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_all_frozen_trigger_words_are_discovered_and_quantifiers_are_not_duplicated`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_B_admission_rejects_removed_group_material_instead_of_changing_the_task`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_comparison_population_cannot_change_definition_in_another_item`|业务断言失败|通过|
|方案 §3.2；M1 §2/5.3 D3|`test_repeated_ranking_words_at_distinct_positions_must_each_be_registered`|业务断言失败|通过|
|旧 v1.3.4 请求/阶段/计算输入保持|`test_frozen_v134_requests_stage_hashes_and_calculation_inputs_match_parent`|通过：旧契约回归保护|通过|
|批次 6 旧关键词门禁替换及旧版保护|`test_new_ranking_records_replace_keyword_gate_but_old_scope_admission_is_preserved`|业务断言失败|通过|

|前端要求|测试名（tests/test_report_audit_m1_frontend.js）|父提交|本批|
|---|---|---|---|
|v135 保留独立来源问题|B6 frozen v135 keeps source identity findings alongside supported meaning|业务断言失败|通过|
|主次问题保留 B 风险|B6 ranking classification errors stay findings with the actual B risk|通过：既有展示回归保护|通过|
|范围未覆盖不被主次支持覆盖|B6 quantifier notices remain independent of ranking support|业务断言失败|通过|

机器可读表：同目录 requirements-results.json。提交与源码/文件清单核对：commit-readback.json。
最终提交号以 Git 和证据回读为准，文档不假装预知自身提交号。
