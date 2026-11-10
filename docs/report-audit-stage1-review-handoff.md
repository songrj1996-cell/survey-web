# 阶段1修复：Claude复验交接单

日期：2026-11-10（北京时间）；执行人：Codex。
范围：仅定性报告→观点洞察→先写作再核验。阶段0已由用户反馈Claude核查通过。
状态：本次指定修复完成离线工程验证，等待Claude复验；整体NO-GO。B20仅核实、有缺口未修。

## 1. 提交与边界

- 分支：`codex/bugfix-postwrite-target-offline`。基线：`d257860786a92cb5b3dbaed769182acd1c803030`。
- 本单随阶段1修复commit提交；准确提交号以交付回复及本工作树`.verification/postwrite-target-offline/validation/stage1-delivery-20261110/commit-readback.json`为准，避免在提交自身内制造循环哈希。
- 未合入、未推送、未部署；本地main仍为`da8b37cfcaa7dcc67baaa3531ef84cd54537ee4e`。不操作真实data。
- 零真实模型调用；旧失败、未知用量和局部结果保留，不据新离线测试改写旧冻结结果。
- 方案草稿`docs/report-audit-target-v1.2-revision-draft.md`单独待用户确认，不纳入本阶段1修复commit。D1–D8及B05/B06/B16未实施。

## 2. 复验命令及实测结果

在本隔离工作树执行，勿直接裸跑会启动真实data写入的测试：

```powershell
python -B scripts/run_report_audit_offline_tests.py --suite related --checks
node --test tests/test_report_audit_target_frontend.js tests/test_report_core_layout_frontend.js tests/test_report_postwrite_comparison_frontend.js tests/test_report_postwrite_frontend.js tests/test_report_postwrite_opening_frontend.js tests/test_report_postwrite_review_frontend.js tests/test_report_postwrite_setting_frontend.js
```

- Python相关回归588/588，通过；分层、compileall app及runner指定变更文件语法检查通过。最终运行82.44秒，不是报告生成耗时。
- 9个守卫进程，越界阻断异常0；守卫范围内真实HTTP/模型请求0。
- 前端既有证据：7个可运行Node套件117/117，HTTP IP实际浏览器DOM 13/13及5项原生交互检查；源文件哈希已与交付核对。
- `tests/test_postwrite_player_cases_frontend.js`缺少playwright依赖，未执行；未安装依赖。实际浏览器合成页面使用当前工作树函数补充证据，但不等于原套件或完整真实页面验收。
- B19 POSIX目录同步为mock分支检查，本机Windows；未做真实断电/故障磁盘试验。

## 3. 本次提交文件清单

- `app/services/report_audit_jobs.py`
- `app/services/report_audit_registration.py`
- `app/services/report_audit_results.py`
- `app/services/report_history.py`
- `app/storage/report_audit_jobs.py`
- `app/storage/report_postwrite_runs.py`
- `static/js/features/report-postwrite-review.js`
- `static/js/features/report.js`
- `tests/test_report_audit_target_contracts.py`
- `tests/test_report_audit_target_frontend.js`
- `tests/test_report_audit_target_integration.py`
- `tests/test_report_audit_target_jobs.py`
- `tests/test_report_audit_target_packing.py`
- `tests/test_report_postwrite_flow.py`
- `tests/test_report_versions.py`
- `scripts/run_report_audit_offline_tests.py`
- `tests/test_report_audit_offline_isolation.py`
- `docs/report-audit-stage1-review-handoff.md`

## 4. 每项行为、测试名与结果

### B21

整体隔离DATA_DIR、临时目录与独立存储路径；阻断真实HTTP和越界写入。

结果：8项对应测试通过（Python项纳入588；Node项纳入117）。

- `tests.test_report_audit_offline_isolation.AsyncOfflineIsolationTests.test_async_http_transport_is_blocked_and_asyncio_itself_works`
- `tests.test_report_audit_offline_isolation.OfflineIsolationTests.test_cold_import_initializes_prompts_settings_and_locks_only_in_sandbox`
- `tests.test_report_audit_offline_isolation.OfflineIsolationTests.test_config_and_all_independent_storage_overrides_are_inside_run`
- `tests.test_report_audit_offline_isolation.OfflineIsolationTests.test_default_http_transports_are_blocked_but_mock_transport_still_works`
- `tests.test_report_audit_offline_isolation.OfflineIsolationTests.test_network_dns_and_unguarded_subprocess_are_blocked`
- `tests.test_report_audit_offline_isolation.OfflineIsolationTests.test_prefix_sibling_and_parent_traversal_are_not_inside_root`
- `tests.test_report_audit_offline_isolation.OfflineIsolationTests.test_spawned_worker_inherits_config_temp_paths_and_write_guard`
- `tests.test_report_audit_offline_isolation.OfflineIsolationTests.test_write_mkdir_delete_and_replace_cannot_escape_approved_run`

质量/速度影响及限制：测试守卫是Python审计钩子/HTTPX防护，不是OS沙箱；不改变生产模型流程。

### B01

停止/异常收齐在途步骤，保存响应后释放租约；立即继续不能重复派发。

结果：8项对应测试通过（Python项纳入588；Node项纳入117）。

- `tests.test_report_audit_target_jobs.JobTests.test_B01_cancelled_collect_without_terminal_event_is_unknown_not_started`
- `tests.test_report_audit_target_jobs.JobTests.test_B01_executor_cancellation_waits_for_response_and_keeps_terminal_usage`
- `tests.test_report_audit_target_jobs.JobTests.test_B01_resume_waits_for_persisted_inflight_lease_without_local_executor`
- `tests.test_report_audit_target_jobs.JobTests.test_B01_step_exception_drains_other_response_before_releasing_lease`
- `tests.test_report_audit_target_jobs.JobTests.test_B01_stop_between_slot_and_prepare_is_cancelled_without_dispatch`
- `tests.test_report_audit_target_jobs.JobTests.test_B01_stop_then_preflight_error_cannot_overwrite_cancelled`
- `tests.test_report_audit_target_jobs.JobTests.test_B01_stop_waiting_slot_then_immediate_continue_dispatches_once`
- `tests.test_report_audit_target_jobs.JobTests.test_B01_stopped_inflight_response_is_durably_saved`

质量/速度影响及限制：停止后特定条件下需等在途请求结束；不承诺供应商已取消或只计费一次。

### B02

瞬时心跳失败继续重试；连续失败停止新增派发，在途结果尽量保存。

结果：4项对应测试通过（Python项纳入588；Node项纳入117）。

- `tests.test_report_audit_target_jobs.JobTests.test_B02_live_owner_survives_expired_clock_but_replaced_token_stays_fenced`
- `tests.test_report_audit_target_jobs.JobTests.test_B02_one_failed_heartbeat_retries_and_long_response_is_accepted`
- `tests.test_report_audit_target_jobs.JobTests.test_B02_persistent_storage_outage_keeps_lease_then_recovers_usage_as_unknown`
- `tests.test_report_audit_target_jobs.JobTests.test_B02_repeated_heartbeat_failure_blocks_new_steps_and_preserves_inflight`

质量/速度影响及限制：持续存储故障仍阻塞派发；恢复和心跳增加本地写入，真实耗时未测。

### B03

停止只改变活动状态；终态状态、原因和revision保留。

结果：2项对应测试通过（Python项纳入588；Node项纳入117）。

- `tests.test_report_audit_target_jobs.JobTests.test_B03_stop_only_changes_active_states`
- `tests.test_report_audit_target_jobs.JobTests.test_B03_stop_preserves_ended_and_blocked_status_reason_and_revision`

质量/速度影响及限制：暂未发现正文质量或新增模型调用路径的直接影响。

### B04

范围与比较独立保存，任一issue优先，其次uncertain，两方supported才supported。

结果：3项对应测试通过（Python项纳入588；Node项纳入117）。

- `tests.test_report_audit_target_packing.ScopeComparisonConservativeTests.test_B04_original_absolute_majority_probe_stays_issue_with_supported_comparison`
- `tests.test_report_audit_target_packing.ScopeComparisonConservativeTests.test_B04_range_and_comparison_all_nine_combinations`
- `tests.test_report_audit_target_packing.ScopeComparisonConservativeTests.test_B04_without_comparison_preserves_range_verdict_and_note`

质量/速度影响及限制：纠正误放后可能出现更多issue/uncertain；不增加独立模型请求。

### B07

支持/合理解释回执必须含允许范围内来源，否则进入原有格式补查。

结果：8项对应测试通过（Python项纳入588；Node项纳入117）。

- `tests.test_report_audit_target_packing.SupportedResultEvidenceTests.test_B07_allowed_refs_preserve_supported_and_inference`
- `tests.test_report_audit_target_packing.SupportedResultEvidenceTests.test_B07_does_not_require_support_receipt_for_ambiguity_or_missing_material`
- `tests.test_report_audit_target_packing.SupportedResultEvidenceTests.test_B07_empty_ref_row_does_not_discard_independent_valid_row`
- `tests.test_report_audit_target_packing.SupportedResultEvidenceTests.test_B07_out_of_scope_reference_does_not_satisfy_support_requirement`
- `tests.test_report_audit_target_packing.SupportedResultEvidenceTests.test_B07_pure_python_quantity_does_not_enter_B_receipt_validation`
- `tests.test_report_audit_target_packing.SupportedResultEvidenceTests.test_B07_scope_support_also_requires_allowed_evidence`
- `tests.test_report_audit_target_packing.SupportedResultEvidenceTests.test_B07_supported_and_inference_without_refs_are_rejected`
- `tests.test_report_audit_target_packing.WriterBFormatIsolation.test_B07_empty_support_retries_only_rejected_frozen_task`

质量/速度影响及限制：无来源回执会按既有上限补查，特定条件下增加请求与等待。

### B08

无法核对仍保留有效错引；交付缺陷仅由可信冻结材料和实际发送记录证明。

结果：8项对应测试通过（Python项纳入588；Node项纳入117）。

- `tests.test_report_audit_target_packing.UnverifiableReceiptTests.test_B08_frozen_source_omitted_from_recorded_delivery_is_proven_defect`
- `tests.test_report_audit_target_packing.UnverifiableReceiptTests.test_B08_full_delivery_and_absent_frozen_material_do_not_prove_omission`
- `tests.test_report_audit_target_packing.UnverifiableReceiptTests.test_B08_lossless_compact_delivery_keeps_same_omission_proof`
- `tests.test_report_audit_target_packing.UnverifiableReceiptTests.test_B08_model_cannot_declare_platform_delivery_defect_without_proof`
- `tests.test_report_audit_target_packing.UnverifiableReceiptTests.test_B08_untrusted_or_wrong_task_delivery_record_is_not_proof`
- `tests.test_report_audit_target_packing.UnverifiableReceiptTests.test_B08_unverifiable_citation_issues_use_normal_validation`
- `tests.test_report_audit_target_packing.UnverifiableReceiptTests.test_B08_unverifiable_keeps_valid_citation_issue_and_missing_context`
- `tests.test_report_audit_target_packing.WriterBFormatIsolation.test_B08_background_binding_preserves_citation_and_uses_recorded_delivery_proof`

质量/速度影响及限制：证据不够时保留材料缺口，不能猜平台漏传；回执验证有本地处理开销。

### B10

普通旧会话保存不能覆盖历史中较新目标核验；保留追问、新版本和旧协议行为。

结果：7项对应测试通过（Python项纳入588；Node项纳入117）。

- `tests.test_report_versions.HistoryStorageTransactionTests.test_B10_different_or_missing_job_id_cannot_replace_authoritative_history_job`
- `tests.test_report_versions.HistoryStorageTransactionTests.test_B10_legacy_resume_attempt_protection_is_unchanged`
- `tests.test_report_versions.HistoryStorageTransactionTests.test_B10_missing_new_comparison_field_does_not_restore_stale_comparison`
- `tests.test_report_versions.HistoryStorageTransactionTests.test_B10_missing_or_invalid_incoming_revision_keeps_published_target_revision`
- `tests.test_report_versions.HistoryStorageTransactionTests.test_B10_new_V2_save_cannot_undo_V1_audit`
- `tests.test_report_versions.HistoryStorageTransactionTests.test_B10_newer_same_job_revision_is_accepted`
- `tests.test_report_versions.HistoryStorageTransactionTests.test_B10_stale_session_save_preserves_newer_target_audit_and_new_followups`

质量/速度影响及限制：额外进行版本比较；不同job不能靠普通保存替换，须专用修订路径。

### B12

HTTP IP下不依赖Web Crypto完成SHA-256，继续/停止具随机操作ID兜底。

结果：3项对应测试通过（Python项纳入588；Node项纳入117）。

- `tests/test_report_audit_target_frontend.js :: B12 continue and stop send unique operation keys when crypto is unavailable`
- `tests/test_report_audit_target_frontend.js :: B12 native randomUUID remains usable for audit actions`
- `tests/test_report_audit_target_frontend.js :: B12 pure JavaScript SHA-256 matches independent UTF-8 and block-boundary vectors`

质量/速度影响及限制：浏览器CPU/内存开销必然存在；50万ASCII字符一次41.5ms，仅本地哈希测量。

### B13

正文后处理后打标，真实DOM决定定位状态；失败明确提示，键盘/版本切换有检查。

结果：3项对应测试通过（Python项纳入588；Node项纳入117）。

- `tests/test_report_audit_target_frontend.js :: B13 decoration errors become explicit unlocated state and refresh the panel`
- `tests/test_report_audit_target_frontend.js :: B13 raw source offsets are pending until current DOM mapping succeeds`
- `tests/test_report_audit_target_frontend.js :: B13 workspace renders audit controls after all report DOM postprocessing`

质量/速度影响及限制：不能建立可靠DOM映射时取消定位；完整真实页面及所有导出未在本批验收。

### B14

点击或键盘打开红标时展开重叠的全部问题，含低风险分句。

结果：1项对应测试通过（Python项纳入588；Node项纳入117）。

- `tests/test_report_audit_target_frontend.js :: B14 opening a sentence includes all overlapping risks and excludes adjacent locations`

质量/速度影响及限制：只按已核实位置重叠展开，不将无定位条目猜绑到相邻句。

### B15

新增original_span唯一位置声明；重复未定位拒收并保留登记反馈，不能同时绑定多处。

结果：6项对应测试通过（Python项纳入588；Node项纳入117）。

- `tests.test_report_audit_target_contracts.B15OccurrenceContracts.test_B15_explicit_second_occurrence_uses_unicode_codepoints`
- `tests.test_report_audit_target_contracts.B15OccurrenceContracts.test_B15_invalid_or_outside_span_never_falls_back_to_first_match`
- `tests.test_report_audit_target_contracts.B15OccurrenceContracts.test_B15_same_paragraph_repetition_is_rejected_without_unique_selection`
- `tests.test_report_audit_target_contracts.B15OccurrenceContracts.test_B15_selected_paragraph_alone_can_make_repeated_sentence_unique`
- `tests.test_report_audit_target_contracts.B15OccurrenceContracts.test_B15_unique_context_and_unchanged_frozen_reference_remain_usable`
- `tests.test_report_audit_target_jobs.JobTests.test_B15_rejected_ambiguous_registration_never_dispatches_B_then_corrects_one_span`

质量/速度影响及限制：C位置错误会拒收；重复原句特定条件下增加有限C纠正轮次，真实输出稳定性未验。

### B17

协调器普通异常不使循环退出；错误每60秒节流、恢复同版本同原因警告一次。

结果：9项对应测试通过（Python项纳入588；Node项纳入117）。

- `tests.test_report_audit_target_jobs.B17CoordinatorTests.test_B17_asyncio_timeout_compatibility_keeps_loop_alive`
- `tests.test_report_audit_target_jobs.B17CoordinatorTests.test_B17_continuous_storage_failure_is_throttled_without_slowing_scans`
- `tests.test_report_audit_target_jobs.B17CoordinatorTests.test_B17_corrupt_file_can_be_repaired_without_restarting_coordinator`
- `tests.test_report_audit_target_jobs.B17CoordinatorTests.test_B17_invalid_JSON_and_ValueError_do_not_end_coordinator`
- `tests.test_report_audit_target_jobs.B17CoordinatorTests.test_B17_recovery_exception_does_not_end_coordinator`
- `tests.test_report_versions.B17RecoveryWarningTests.test_B17_new_reason_warns_but_a_previous_reason_is_not_repeated`
- `tests.test_report_versions.B17RecoveryWarningTests.test_B17_removed_pending_versions_release_warning_state`
- `tests.test_report_versions.B17RecoveryWarningTests.test_B17_repeated_same_cause_warns_once_for_each_version`
- `tests.test_report_versions.B17RecoveryWarningTests.test_B17_success_clears_suppression_for_later_failure`

质量/速度影响及限制：重复故障明细会减少；扫描/恢复尝试频率不变，生产解释器版本未核实。

### B19

检查点替换前flush/fsync；支持平台替换后同步目录，保留锁内重试和Windows限制。

结果：5项对应测试通过（Python项纳入588；Node项纳入117）。

- `tests.test_report_audit_target_jobs.B19JobDurabilityTests.test_B19_job_file_sync_precedes_replace_then_directory_sync`
- `tests.test_report_audit_target_jobs.B19JobDurabilityTests.test_B19_sync_helpers_skip_windows_and_close_posix_directory_descriptor`
- `tests.test_report_postwrite_flow.B19RunDurabilityTests.test_B19_directory_sync_failure_is_reported_after_replacement`
- `tests.test_report_postwrite_flow.B19RunDurabilityTests.test_B19_failed_file_sync_keeps_previous_checkpoint`
- `tests.test_report_postwrite_flow.B19RunDurabilityTests.test_B19_flush_and_file_sync_precede_replace_and_directory_sync`

质量/速度影响及限制：额外同步I/O必然发生，慢磁盘可能增加保存等待；Windows未同步目录，不保证断电不丢目录项。

## 5. B20只读核实结论

发现缺口，未修复。实际`run_job`默认collector调用`collect_chat_completion`；最低请求适配器被fake替代，未发真实HTTP。以合成用户核对成功、失败、用量未知三组，每组经历C/A补充/B共3次合成尝试。
未手工绑定个人用量观察器的后台组：job ledger各保存3次，个人账本新增记录0。手工绑定观察器的正对照组：个人账本各新增1条、call_count=3；失败/未知用量分别保留为未知。
原因边界：lifespan后台上下文未创建并绑定个人用量recorder；job局部账本与个人账本是两条路径。`call_model`本身主要处理配置/参数，不能仅因调用它就判定个人账本已记账。
授权/历史绑定为合成夹具替身，不是权限或正式真实流程验收。未触碰真实个人用量文件。B20修复须另行列文件、风险和验证申请，不能在本commit夹带。

## 6. 验证证据与失败保留

证据根目录：本工作树`.verification/postwrite-target-offline/validation/`，均不纳入代码提交；以下是本地复验路径。

| 内容 | 相对验证目录 |
|---|---|
| 最终后端回归 | `9abfaa50/summary.json`、`9abfaa50/tests.log` |
| B21 | `abcf704e/final-readback.json` |
| B01–B03 | `d143143b/B01-B03-readback.json` |
| B04/B07 | `f7bbf279/B04-B07-readback.json` |
| B08/B10 | `a5593281/B08-B10-readback.json` |
| B12–B14 | `fb1214a1/B12-B14-readback.json`、浏览器截图和DOM |
| B17 | `c4845671/B17-readback.json` |
| B15/B19定向 | `c5101a0a/B15-B19-targeted.json` |
| B20核实 | `c5b2c348/B20-readback.json`；复验脚本`B20-verify.py` |
| 本次汇总、哈希及提交回读 | `stage1-delivery-20261110/` |

保留的失败包括：B15/B19修复前`6ed51058`（含新增测试缺Path导入的错误）；首次完整回归`58938f30`（7条失败均为旧写入拦截点不适用）；修正测试观察点后`467ee953`全部通过。最后调整B19重试成功日志至目录同步之后，`9abfaa50`再次588/588通过。其他批次失败仍见各readback，不删除或替写。

## 7. Claude复验重点及未完成项

1. 对基线检查本commit的14项指定修复，核对每项真实行为与测试，不以测试名或绿色汇总替代代码审查。
2. 特别核查在途结果落盘与租约、来源及结果接收、旧会话覆盖保护、B15位置/冻结兼容、B19同步失败边界。
3. B20缺口、B05/B06/B16、D1–D8以及执行单其余未实施项均未关闭；本单不是“阶段1全部问题已解决”的声明。
4. 真实流程、语义质量、生产解释器版本、完整页面/实际导出和原玩家案例专用浏览器套件仍有未验项。
5. 复验保持零真实调用，不修改真实data；发现新问题只报告。方案草稿另交用户确认，不按草稿擅自改代码。
