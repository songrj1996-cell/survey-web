# 报告核验 v1.3 行为与测试对照表

沿用方案第7节的24个行为组及旧条款。工程离线证据不等于正式质量验收，整体 NO-GO。范围开关保持关闭，真实 C/B 与正式范围验收未执行。

| 行为组 | 旧条款追踪 | 具体测试 ID | 人工或真实验收项 ID | 当前状态 |
|---|---|---|---|---|
| 唯一入口、A首次请求不变 | R02；A01、A49；G01 | `tests.test_report_audit_target_integration.OfflineWriterPreparation.test_offline_requests_equal_production_A_without_executing_or_inventing_usage` | MANUAL-BEHAVIOR-01 | 仅部分覆盖（缺真实入口与首次写作验收） |
| 正文先保存可读、首次失败不冒称成文 | R01、R16；A02–A04；G02 | `tests.test_report_audit_target_integration.SaveBeforeAudit.test_formal_body_is_saved_even_when_job_creation_fails` | MANUAL-BEHAVIOR-02 | 仅部分覆盖（缺真实正文可读性验收） |
| 登记实质判断和核心必要支撑 | R09、R17；A05–A07、A21、A40、A41；G03 | `tests.test_report_audit_m1_b3.ItemAcceptanceTests.test_REG_ITEM_01_five_rows_keep_three_and_correct_only_failed_two` | MANUAL-BEHAVIOR-03 | 需人工验收（MANUAL-BEHAVIOR-03，未执行） |
| 必要材料交齐后才交B | R03、R08；A08、A10–A12、A43、A55；H05；G07 | `tests.test_report_audit_m1_b6.RankingTests.test_RANK_02_only_supporting_cases_rejects_only_the_ranking_item` | MANUAL-BEHAVIOR-04 | 仅部分覆盖（缺真实C登记材料完整性验收） |
| B独立判断，问题结论不回流求通过 | R04、R07；A09、A46、A50；H06、H07；G04、G05 | `tests.test_report_audit_target_packing.PacketTests.test_core_unsupported_claim_can_be_a_valid_issue` | MANUAL-BEHAVIOR-05 | 需真实运行验证（未执行） |
| 单任务完整、容量与路由可信 | R08；A13、A14；G09 | `tests.test_report_audit_target_packing.PacketTests.test_unknown_capacity_never_admitted` | MANUAL-BEHAVIOR-06 | 仅部分覆盖（缺真实规模与网关容量验收） |
| 结果只引用本任务来源 | R04；A15；G07 | `tests.test_report_audit_target_packing.PacketTests.test_one_unauthorized_result_does_not_erase_other_valid_result` | 无 | 离线测试已覆盖（含测试名） |
| 客观统计精确、主观范围标精度 | R12；A16–A20；G06 | `tests.test_report_audit_m2_w5.W5Tests.test_RANGE_DISCRETE_01_every_integer_at_all_four_population_sizes` | MANUAL-BEHAVIOR-08 | 仅部分覆盖（范围开关关闭，缺人工样本与正式范围验收） |
| 来源通过不能掩盖原意错误或错引 | R05；A22；G04 | `tests.test_report_audit_m1_b5.IdentityTests.test_coordinator_persists_source_identity_even_with_supported_B_and_never_returns_to_C` | MANUAL-BEHAVIOR-09 | 仅部分覆盖（缺真实错引与原意对照验收） |
| 乱序局部保存、有限恢复不倍增 | R10、R11；A23–A26；G10 | `tests.test_report_audit_m1_b3.ItemAcceptanceTests.test_coordinator_completes_partial_C_and_B_without_repeating_finished_work` | MANUAL-BEHAVIOR-10 | 仅部分覆盖（缺真实C与B重试稳定性验收） |
| 关页、刷新、崩溃恢复 | R13；A27；G10 | `tests.test_report_audit_m2_w4.W4Tests.test_MODE_OFF_01_existing_history_marker_recovers_once_after_create_publish_crash` | MANUAL-BEHAVIOR-11 | 仅部分覆盖（缺生产关停宽限与真实页面恢复验收） |
| 租约与在途结果不被抢跑覆盖 | R13；A28；G10 | `tests.test_report_audit_target_jobs.JobTests.test_B01_stopped_inflight_response_is_durably_saved` | MANUAL-BEHAVIOR-12 | 仅部分覆盖（缺生产关停与多进程保证） |
| 保存失败、未知结果和用量不虚报 | R15；A29；G12 | `tests.test_report_audit_target_integration.HistoryTransactions.test_nested_read_is_reentrant_callback_failure_keeps_old_file_and_releases_lock` | MANUAL-BEHAVIOR-13 | 仅部分覆盖（缺POSIX断电持久性与真实计费窗口验收） |
| 旧会话、新版本、追问与继续不互相覆盖 | R10；A30；G10 | `tests.test_report_audit_target_integration.VersionIntegration.test_background_update_preserves_qa_and_other_versions` | 无 | 仅部分覆盖（历史并发合成已测，旧会话追问与继续的真实入口未验） |
| 规则变更不偷偷替换固定任务 | R18；A31、A51；H04；G08 | `tests.test_report_audit_m2_w3.W3Tests.test_REVISION_01_reuse_has_new_job_empty_ledger_and_exact_original_inputs`、`tests.test_report_audit_m2_w5.W5Tests.test_legacy_payload_fixture_covers_all_six_published_versions` | 无 | 离线测试已覆盖（含测试名） |
| 红标准确、同句全问题、失败提示 | R01；A32、A33；G11 | `tests.test_report_audit_m2_w2.W2Tests.test_RENAME_01_target_body_binding_job_and_session_stay_fixed` | MANUAL-BEHAVIOR-16 | 仅部分覆盖（合成DOM已测，缺长Markdown及完整页面人工验收） |
| 切版本、重渲染及模型HTML安全 | R01；A34；G11 | `tests.test_report_audit_m2_w3.W3Tests.test_revision_pointer_and_saved_original_writer_survive_a_native_version_reload` | MANUAL-BEHAVIOR-17 | 仅部分覆盖（缺完整页面及不可信内容人工验收） |
| 普通导出仅固定正文 | R14；A35；G11 | `tests.test_report_audit_m2_w2.W2Tests.test_RENAME_03_history_filename_new_session_filename_old_bodies_equal` | MANUAL-BEHAVIOR-18 | 仅部分覆盖（本地导出内容已测，缺实际交付导出验收） |
| 分阶段用量、时间与中文失败日志 | R15；A36、A39；G12 | `tests.test_report_audit_target_jobs.JobTests.test_B20_actual_default_adapter_accounts_C_A_B_without_outer_recorder` | MANUAL-BEHAVIOR-19 | 仅部分覆盖（缺真实计费与生产日志验收） |
| 所有者、只读、凭证及旧记录兼容 | R13；A37、A38；G11 | `tests.test_report_audit_m2_w3.W3Tests.test_REVISION_02_admin_still_requires_the_original_history_owner_and_frozen_materials` | MANUAL-BEHAVIOR-20 | 仅部分覆盖（缺生产权限与旧记录实样验收） |
| 固定结论、原引用与来源性质 | R05、R06；A42、A44、A45、A48；H01–H04 | `tests.test_report_audit_target_packing.PacketTests.test_mixed_source_provenance_keeps_real_original_citation_issues_independent` | MANUAL-BEHAVIOR-21 | 仅部分覆盖（缺真实来源性质与原意人工对照验收） |
| 独立合格项不被其他缺口卡住 | R10；A47、A52；G08 | `tests.test_report_audit_m1_b3.ItemAcceptanceTests.test_bad_global_material_request_does_not_discard_independently_valid_rows` | 无 | 离线测试已覆盖（含测试名） |
| 缺材料、歧义、未执行不混淆 | R19；A53、A54；H08；G06、G07 | `tests.test_report_audit_m2_w5.W5Tests.test_MERGE_03_04_05_06_independent_states_never_imply_support` | MANUAL-BEHAVIOR-23 | 仅部分覆盖（合成B16分类已测，缺真实歧义与材料缺失验收） |
| 终态不代替有效核验和正式验收 | R16、R20；A56；G09、G13 | `tests.test_report_audit_m2_w5.W5Tests.test_RANGE_GATE_01_02_03_requires_each_independent_precondition` | MANUAL-BEHAVIOR-24 | 需人工验收（MANUAL-BEHAVIOR-24，未执行） |

## 验收用例 ID 索引

提交指首次实现该测试的提交；M2最终回归证据见总交接。

| 用例 ID | 测试方法全名 | 所在提交 |
|---|---|---|
| REG-ITEM-01 | `tests.test_report_audit_m1_b3.ItemAcceptanceTests.test_REG_ITEM_01_five_rows_keep_three_and_correct_only_failed_two` | 5201595 |
| REG-ITEM-02 | `tests.test_report_audit_m1_b3.ItemAcceptanceTests.test_REG_ITEM_02_missing_entire_numeric_row_keeps_key_and_quota_across_restart_and_rebatch` | 5201595 |
| NUM-UNIT-01 | `tests.test_report_audit_m1_b4.NumericTests.test_NUM_UNIT_01_reason_required_only_rejects_offending_item` | 22b8af6 |
| NUM-OTHER-01 | `tests.test_report_audit_m1_b4.NumericTests.test_NUM_OTHER_01_requires_reason_even_without_unit` | 22b8af6 |
| IDENTITY-01 | `tests.test_report_audit_m1_b5.IdentityTests.test_IDENTITY_01_all_relationships_keep_mismatch_and_only_attribution_is_direct_issue` | 2a984db |
| IDENTITY-02 | `tests.test_report_audit_m1_b5.IdentityTests.test_IDENTITY_02_R6_and_R006_are_integer_equal_to_source_row_6` | 2a984db |
| IDENTITY-03 | `tests.test_report_audit_m1_b5.IdentityTests.test_IDENTITY_03_custom_missing_mapping_only_blocks_its_own_item` | 2a984db |
| RANK-01 | `tests.test_report_audit_m1_b6.RankingTests.test_RANK_01_non_group_values_names_and_suggestions_reach_B_without_comparison` | 7e132ae |
| RANK-02 | `tests.test_report_audit_m1_b6.RankingTests.test_RANK_02_only_supporting_cases_rejects_only_the_ranking_item` | 7e132ae |
| RANK-03 | `tests.test_report_audit_m1_b6.RankingTests.test_RANK_03_wrong_non_group_classification_is_saved_as_a_B_issue` | 7e132ae |
| RANK-04 | `tests.test_report_audit_m1_b6.RankingTests.test_RANK_04_duplicate_and_omitted_hit_fail_without_rejecting_siblings` | 7e132ae |
| RANK-05 | `tests.test_report_audit_m1_b6.RankingTests.test_RANK_05_quotes_player_opinions_and_author_synthesis_are_never_exempt` | 7e132ae |
| RANK-06 | `tests.test_report_audit_m1_b6.RankingTests.test_RANK_06_near_ties_remain_B_ambiguity_with_all_material` | 7e132ae |
| RANGE-THRESHOLD-01 | `tests.test_report_audit_m2_w5.W5Tests.test_RANGE_THRESHOLD_01_rough_intervals_cross_proportion_and_existence_boundaries` | bf6fafa |
| RANGE-DISCRETE-01 | `tests.test_report_audit_m2_w5.W5Tests.test_RANGE_DISCRETE_01_every_integer_at_all_four_population_sizes` | bf6fafa |
| ALL-01 | `tests.test_report_audit_m2_w5.W5Tests.test_ALL_01_02_10_100_only_rough_intervals_allow_single_missing_uncertainty` | bf6fafa |
| ALL-02 | `tests.test_report_audit_m2_w5.W5Tests.test_ALL_01_02_10_100_only_rough_intervals_allow_single_missing_uncertainty` | bf6fafa |
| ALL-10 | `tests.test_report_audit_m2_w5.W5Tests.test_ALL_01_02_10_100_only_rough_intervals_allow_single_missing_uncertainty` | bf6fafa |
| ALL-100 | `tests.test_report_audit_m2_w5.W5Tests.test_ALL_01_02_10_100_only_rough_intervals_allow_single_missing_uncertainty` | bf6fafa |
| MERGE-01 | `tests.test_report_audit_m2_w5.W5Tests.test_MERGE_01_double_evaluated_retains_all_nine_conservative_results` | bf6fafa |
| MERGE-02 | `tests.test_report_audit_m2_w5.W5Tests.test_MERGE_02_uncovered_or_absent_range_takes_each_actual_comparison_verdict` | bf6fafa |
| MERGE-03 | `tests.test_report_audit_m2_w5.W5Tests.test_MERGE_03_04_05_06_independent_states_never_imply_support` | bf6fafa |
| MERGE-04 | `tests.test_report_audit_m2_w5.W5Tests.test_MERGE_03_04_05_06_independent_states_never_imply_support` | bf6fafa |
| MERGE-05 | `tests.test_report_audit_m2_w5.W5Tests.test_MERGE_03_04_05_06_independent_states_never_imply_support` | bf6fafa |
| MERGE-06 | `tests.test_report_audit_m2_w5.W5Tests.test_MERGE_03_04_05_06_independent_states_never_imply_support` | bf6fafa |
| QUANT-01 | `tests.test_report_audit_m2_w5.W5DispatchTests.test_QUANT_01_02_longest_words_and_outside_words_keep_separate_rule_states` | bf6fafa |
| QUANT-02 | `tests.test_report_audit_m2_w5.W5DispatchTests.test_QUANT_01_02_longest_words_and_outside_words_keep_separate_rule_states` | bf6fafa |
| RANGE-GATE-01 | `tests.test_report_audit_m2_w5.W5Tests.test_RANGE_GATE_01_02_03_requires_each_independent_precondition` | bf6fafa |
| RANGE-GATE-02 | `tests.test_report_audit_m2_w5.W5Tests.test_RANGE_GATE_01_02_03_requires_each_independent_precondition` | bf6fafa |
| RANGE-GATE-03 | `tests.test_report_audit_m2_w5.W5Tests.test_RANGE_GATE_01_02_03_requires_each_independent_precondition` | bf6fafa |
| RENAME-01 | `tests.test_report_audit_m2_w2.W2Tests.test_RENAME_01_target_body_binding_job_and_session_stay_fixed` | b97071a |
| RENAME-02 | `tests.test_report_audit_m2_w2.W2Tests.test_RENAME_02_mixed_target_and_quick_versions_follow_their_own_rules` | b97071a |
| RENAME-03 | `tests.test_report_audit_m2_w2.W2Tests.test_RENAME_03_history_filename_new_session_filename_old_bodies_equal` | b97071a |
| REVISION-01 | `tests.test_report_audit_m2_w3.W3Tests.test_REVISION_01_reuse_has_new_job_empty_ledger_and_exact_original_inputs` | 7acb5af |
| REVISION-02 | `tests.test_report_audit_m2_w3.W3Tests.test_REVISION_02_owner_survey_developer_and_unlogged_requests_are_denied` | 7acb5af |
| REVISION-03 | `tests.test_report_audit_m2_w3.W3Tests.test_REVISION_03_actual_additive_C_receipt_is_traced_without_replacing_old_evidence` | 7acb5af |
| MODE-OFF-01 | `tests.test_report_audit_m2_w4.W4Tests.test_MODE_OFF_01_existing_history_marker_recovers_once_after_create_publish_crash` | f38f618 |
| PAUSE-01 | `tests.test_report_audit_m2_w4.W4Tests.test_PAUSE_01_each_real_C_A_B_entry_makes_no_new_dispatch` | f38f618 |
| PAUSE-02 | `tests.test_report_audit_m2_w4.W4Tests.test_PAUSE_02_inflight_response_is_saved_after_pause` | f38f618 |
| PAUSE-03 | `tests.test_report_audit_m2_w4.W4Tests.test_PAUSE_03_pause_after_real_slot_acquisition_cannot_dispatch_or_charge` | f38f618 |
| PAUSE-04 | `tests.test_report_audit_m2_w4.W4Tests.test_PAUSE_04_actual_process_reload_keeps_saved_pause` | f38f618 |
| PAUSE-05 | `tests.test_report_audit_m2_w4.W4Tests.test_PAUSE_05_nonadmin_cannot_pause_or_resume_even_in_local_mode` | f38f618 |
| PAUSE-06 | `tests.test_report_audit_m2_w4.W4Tests.test_PAUSE_06_resume_does_not_unlock_cancelled_blocked_or_completed_jobs` | f38f618 |
| PAUSE-07 | `tests.test_report_audit_m2_w4.W4Tests.test_PAUSE_07_paused_run_does_not_add_attempts_calls_or_failures` | f38f618 |
| PERF-01 | `tests.test_report_audit_m2_w1.W1Tests.test_fixture_has_exact_blocks_characters_and_minimum_anchors` | 4b1ebf4 |

## 验证边界

G04正式质量验收未通过：需用户确认人工样本、独立批准启用和验收，并实际开启范围功能。测试中的开关修改仅限隔离合成任务。生产关停宽限、recover_pending_target_audits中途取消安全性、真实断电、真实C/B稳定性均未由本表确认。

前端B16另见 tests/test_report_audit_m2_w5_frontend.js；Node测试不伪装成unittest索引。DOM证据在W5交接。F1–F6已通过用户提供的Claude复验回执；这不构成整体质量通过。

PERF-01当前映射用于证明夹具可复现、统计口径有效；完整五次时延与纯缓存前后记录在W1交接和最终总交接中。未满五次的当前大夹具暂不形成最终统计。
