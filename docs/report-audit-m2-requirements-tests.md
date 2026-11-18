# M2 需求与测试总对照

工作项来自桌面《报告核验目标模式-M1收尾与M2全部剩余开发要求.md》第4、5部分；各子表逐项列具体方法，不引用整个套件代替测试。表中“通过”只指本地离线工程检查，整体NO-GO。完整提交、文件和summary见总交接。

| 工作项 | 对应要求 | 具体子表 |
|---|---|---|
| W0 | M2第4部分W0；W7见总交付要求 | 本文件W0节 |
| W1 | M2第4部分W1；W7见总交付要求 | 本文件W1节 |
| W2 | M2第4部分W2；W7见总交付要求 | 本文件W2节 |
| W3 | M2第4部分W3；W7见总交付要求 | 本文件W3节 |
| W4 | M2第4部分W4；W7见总交付要求 | 本文件W4节 |
| W5 | M2第4部分W5；W7见总交付要求 | 本文件W5节 |
| W6 | M2第4部分W6；W7见总交付要求 | 本文件W6节 |
| W7 | M2第4部分W7；W7见总交付要求 | 本文件W7节 |

## W0

证据：`.verification/postwrite-target-offline/validation/4d12628d/summary.json`；父提交：`8fb5f613cfb54c8d597142feb8670ccfa835eb0c`。

| 要求编号 | 原文出处 | 测试名全名 | 实际父提交结果 | 本提交结果 |
|---|---|---|---|---|
| W0-01 | M2第4部分W0；第5.1/5.2自测 | `tests.test_report_audit_m2_w0.W0Tests.test_O1_protocol_baseline_and_each_historical_parent_are_separate` | 业务断言失败 | 通过 |
| W0-02 | M2第4部分W0；第5.1/5.2自测 | `tests.test_report_audit_m2_w0.W0Tests.test_T6a_local_ID_cannot_relocate_an_accepted_item_to_an_uncovered_sentence` | 通过：旧行为回归保护，已有守卫或语义保持，不宣称新增实现 | 通过 |
| W0-03 | M2第4部分W0；第5.1/5.2自测 | `tests.test_report_audit_m2_w0.W0Tests.test_T6a_new_ID_cannot_cover_an_accepted_item_even_without_pending_targets` | 通过：旧行为回归保护，已有守卫或语义保持，不宣称新增实现 | 通过 |
| W0-04 | M2第4部分W0；第5.1/5.2自测 | `tests.test_report_audit_m2_w0.W0Tests.test_T6a_frozen_item_mutation_is_rejected_after_registration` | 通过：旧行为回归保护，已有守卫或语义保持，不宣称新增实现 | 通过 |
| W0-05 | M2第4部分W0；第5.1/5.2自测 | `tests.test_report_audit_m2_w0.W0Tests.test_T6b_original_span_narrows_ambiguous_candidates_to_the_second_occurrence` | 通过：旧行为回归保护，已有守卫或语义保持，不宣称新增实现 | 通过 |
| W0-06 | M2第4部分W0；第5.1/5.2自测 | `tests.test_report_audit_m2_w0.W0Tests.test_T6b_candidate_search_does_not_stop_at_first_unselected_occurrence` | 通过：旧行为回归保护，已有守卫或语义保持，不宣称新增实现 | 通过 |
| W0-07 | M2第4部分W0；第5.1/5.2自测 | `tests.test_report_audit_m2_w0.W0Tests.test_T6c_delivery_hash_alone_is_checked_when_the_registered_revision_is_unchanged` | 通过：旧行为回归保护，已有守卫或语义保持，不宣称新增实现 | 通过 |
| W0-08 | M2第4部分W0；第5.1/5.2自测 | `tests.test_report_audit_m2_w0.W0Tests.test_T6c_manifest_hash_alone_is_checked_when_body_and_blocks_are_unchanged` | 通过：旧行为回归保护，已有守卫或语义保持，不宣称新增实现 | 通过 |
| W0-09 | M2第4部分W0；第5.1/5.2自测 | `tests.test_report_audit_m2_w0.W0Tests.test_T4_coordinator_retains_complete_local_identity_issue_contents` | 通过：旧行为回归保护，已有守卫或语义保持，不宣称新增实现 | 通过 |


## W1

测算工具与纯缓存分开提交、各用实际父提交；工具已有测试在缓存提交上通过不被重算成新功能。

证据：`.verification/postwrite-target-offline/validation/01a28d6d/summary.json`；父提交：`bf6fafa1181f2884e5bb7d17e233dd7e52a5b581`。

| 要求编号 | 原文出处 | 测试名全名 | 实际父提交结果 | 本提交结果 |
|---|---|---|---|---|
| W1-01 | M2第4部分W1；第5.1/5.2自测 | `tests.test_report_audit_m2_w1.W1Tests.test_fixture_has_exact_blocks_characters_and_minimum_anchors` | 业务断言失败 | 通过 |
| W1-02 | M2第4部分W1；第5.1/5.2自测 | `tests.test_report_audit_m2_w1.W1Tests.test_measurement_uses_median_and_maximum_of_all_five_runs` | 业务断言失败 | 通过 |
| W1-03 | M2第4部分W1；第5.1/5.2自测 | `tests.test_report_audit_m2_w1.W1Tests.test_fewer_than_five_repetitions_cannot_be_final_evidence` | 业务断言失败 | 通过 |
| W1-04 | M2第4部分W1；第5.1/5.2自测 | `tests.test_report_audit_m2_w1.W1Tests.test_unapproved_fixture_scale_is_rejected` | 业务断言失败 | 通过 |

证据：`.verification/postwrite-target-offline/validation/ff03d748/summary.json`；父提交：`890226a7287625bb2db96d51eece477b40ff99dd`。

| 要求编号 | 原文出处 | 测试名全名 | 实际父提交结果 | 本提交结果 |
|---|---|---|---|---|
| W1-05 | M2第4部分W1；第5.1/5.2自测 | `tests.test_report_audit_m2_w1.CachePreservationTests.test_create_computes_the_body_manifest_once_without_changing_native_content` | 业务断言失败 | 通过 |
| W1-06 | M2第4部分W1；第5.1/5.2自测 | `tests.test_report_audit_m2_w1.CachePreservationTests.test_capacity_fallback_reuses_the_same_complete_manifest_once` | 业务断言失败 | 通过 |
| W1-07 | M2第4部分W1；第5.1/5.2自测 | `tests.test_report_audit_m2_w1.CachePreservationTests.test_guard_still_rechecks_body_hash_and_the_full_frozen_packet` | 通过：旧行为回归保护，已有守卫或语义保持，不宣称新增实现 | 通过 |
| W1-08 | M2第4部分W1；第5.1/5.2自测 | `tests.test_report_audit_m2_w1.CachePreservationTests.test_manifest_hash_and_frozen_inputs_remain_separately_protected` | 通过：旧行为回归保护，已有守卫或语义保持，不宣称新增实现 | 通过 |


## W2

证据：`.verification/postwrite-target-offline/validation/7276fb15/summary.json`；父提交：`e88c922539ef28457112c06983ad4066ba57c8d2`。

| 要求编号 | 原文出处 | 测试名全名 | 实际父提交结果 | 本提交结果 |
|---|---|---|---|---|
| W2-01 | M2第4部分W2；第5.1/5.2自测 | `tests.test_report_audit_m2_w2.W2Tests.test_RENAME_01_target_body_binding_job_and_session_stay_fixed` | 业务断言失败 | 通过 |
| W2-02 | M2第4部分W2；第5.1/5.2自测 | `tests.test_report_audit_m2_w2.W2Tests.test_RENAME_01_real_process_reload_keeps_binding_and_selected_name` | 业务断言失败 | 通过 |
| W2-03 | M2第4部分W2；第5.1/5.2自测 | `tests.test_report_audit_m2_w2.W2Tests.test_RENAME_02_mixed_target_and_quick_versions_follow_their_own_rules` | 业务断言失败 | 通过 |
| W2-04 | M2第4部分W2；第5.1/5.2自测 | `tests.test_report_audit_m2_w2.W2Tests.test_RENAME_03_history_filename_new_session_filename_old_bodies_equal` | 业务断言失败 | 通过 |
| W2-05 | M2第4部分W2；第5.1/5.2自测 | `tests.test_report_audit_m2_w2.W2Tests.test_target_binding_without_protocol_still_protects_body` | 业务断言失败 | 通过 |
| W2-06 | M2第4部分W2；第5.1/5.2自测 | `tests.test_report_audit_m2_w2.W2Tests.test_plain_legacy_rename_and_sanitization_keep_original_behavior` | 通过：旧行为回归保护，已有守卫或语义保持，不宣称新增实现 | 通过 |
| W2-07 | M2第4部分W2；第5.1/5.2自测 | `tests.test_report_audit_m2_w2.W2Tests.test_completed_results_and_running_lease_are_never_renamed` | 业务断言失败 | 通过 |
| W2-08 | M2第4部分W2；第5.1/5.2自测 | `tests.test_report_audit_m2_w2.W2Tests.test_RENAME_01_continue_entry_uses_the_real_binding_without_a_model_call` | 业务断言失败 | 通过 |

前端独立用例（Node；不伪装成unittest方法）：

| 用例 | 来源 | 实际父提交 | 本提交 |
|---|---|---|---|
| RENAME-01 frontend preserves fixed body and audit binding while updating names | `tests/test_report_audit_m2_w2_frontend.js` | 业务断言失败 | 通过 |
| RENAME-02 frontend keeps ordinary report H1 renaming | `tests/test_report_audit_m2_w2_frontend.js` | 业务断言失败 | 通过 |
| RENAME-03 UI contains fixed-body explanation and selected-version name | `tests/test_report_audit_m2_w2_frontend.js` | 业务断言失败 | 通过 |


## W3

证据：`.verification/postwrite-target-offline/validation/c09113f1/summary.json`；父提交：`b97071a4698d47dd16a544db7a6604a38331cfca`。

| 要求编号 | 原文出处 | 测试名全名 | 实际父提交结果 | 本提交结果 |
|---|---|---|---|---|
| W3-01 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_REVISION_01_reuse_has_new_job_empty_ledger_and_exact_original_inputs` | 业务断言失败 | 通过 |
| W3-02 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_REVISION_01_each_required_field_is_rejected_without_creating_a_revision` | 业务断言失败 | 通过 |
| W3-03 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_REVISION_02_owner_survey_developer_and_unlogged_requests_are_denied` | 业务断言失败 | 通过 |
| W3-04 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_revision_idempotency_and_superseded_pointer_do_not_edit_old_job_bytes` | 业务断言失败 | 通过 |
| W3-05 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_REVISION_03_no_difference_plan_and_changes_to_protected_fields_are_rejected` | 业务断言失败 | 通过 |
| W3-06 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_REVISION_03_legacy_upgrade_has_explicit_additions_and_keeps_original_packet` | 业务断言失败 | 通过 |
| W3-07 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_unknown_old_usage_stays_unknown_and_is_not_booked_as_new_calls` | 业务断言失败 | 通过 |
| W3-08 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_REVISION_02_admin_still_requires_the_original_history_owner_and_frozen_materials` | 业务断言失败 | 通过 |
| W3-09 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_old_lifetime_attempt_prefixes_are_not_reset_by_a_new_revision` | 业务断言失败 | 通过 |
| W3-10 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_reuse_keeps_original_B_material_from_declared_necessary_supports` | 业务断言失败 | 通过 |
| W3-11 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_REVISION_03_actual_additive_C_receipt_is_traced_without_replacing_old_evidence` | 业务断言失败 | 通过 |
| W3-12 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_REVISION_03_registered_change_to_source_or_target_is_rejected_per_item` | 业务断言失败 | 通过 |
| W3-13 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_missing_fields_cannot_be_added_as_empty_arrays_without_their_own_plan` | 业务断言失败 | 通过 |
| W3-14 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_real_router_admin_guard_rejects_owner_developer_and_local_requests` | 业务断言失败 | 通过 |
| W3-15 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_real_ASGI_revision_route_is_available_and_nonadmin_posts_are_denied` | 业务断言失败 | 通过 |
| W3-16 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_revision_store_rejects_immutable_plan_replacement_without_writing` | 业务断言失败 | 通过 |
| W3-17 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_new_revision_real_dispatch_still_requires_its_original_owner_credential` | 业务断言失败 | 通过 |
| W3-18 | M2第4部分W3；第5.1/5.2自测 | `tests.test_report_audit_m2_w3.W3Tests.test_revision_pointer_and_saved_original_writer_survive_a_native_version_reload` | 业务断言失败 | 通过 |

前端独立用例（Node；不伪装成unittest方法）：

| 用例 | 来源 | 实际父提交 | 本提交 |
|---|---|---|---|
| REVISION-01 selecting a fresh revision never inherits the old job counter, body or ledger | `tests/test_report_audit_m2_w3_frontend.js` | 业务断言失败 | 通过 |
| REVISION-03 supplement requests carry per-old-item additive plans and no replacement evidence | `tests/test_report_audit_m2_w3_frontend.js` | 业务断言失败 | 通过 |
| REVISION-02 ordinary users cannot submit from the frontend capability state | `tests/test_report_audit_m2_w3_frontend.js` | 业务断言失败 | 通过 |
| revision-aware decoration keys include the immutable job and revision identities | `tests/test_report_audit_m2_w3_frontend.js` | 业务断言失败 | 通过 |


## W4

证据：`.verification/postwrite-target-offline/validation/07ae927a/summary.json`；父提交：`7acb5af0cba77651c1847bde0164f54b4c95019a`。

| 要求编号 | 原文出处 | 测试名全名 | 实际父提交结果 | 本提交结果 |
|---|---|---|---|---|
| W4-01 | M2第4部分W4；第5.1/5.2自测 | `tests.test_report_audit_m2_w4.W4Tests.test_PAUSE_01_each_real_C_A_B_entry_makes_no_new_dispatch` | 业务断言失败 | 通过 |
| W4-02 | M2第4部分W4；第5.1/5.2自测 | `tests.test_report_audit_m2_w4.W4Tests.test_PAUSE_02_inflight_response_is_saved_after_pause` | 业务断言失败 | 通过 |
| W4-03 | M2第4部分W4；第5.1/5.2自测 | `tests.test_report_audit_m2_w4.W4Tests.test_PAUSE_03_pause_after_real_slot_acquisition_cannot_dispatch_or_charge` | 业务断言失败 | 通过 |
| W4-04 | M2第4部分W4；第5.1/5.2自测 | `tests.test_report_audit_m2_w4.W4Tests.test_PAUSE_03_multiple_actual_slot_waiters_cannot_cross_the_pause` | 业务断言失败 | 通过 |
| W4-05 | M2第4部分W4；第5.1/5.2自测 | `tests.test_report_audit_m2_w4.W4Tests.test_PAUSE_04_actual_process_reload_keeps_saved_pause` | 业务断言失败 | 通过 |
| W4-06 | M2第4部分W4；第5.1/5.2自测 | `tests.test_report_audit_m2_w4.W4Tests.test_PAUSE_05_nonadmin_cannot_pause_or_resume_even_in_local_mode` | 业务断言失败 | 通过 |
| W4-07 | M2第4部分W4；第5.1/5.2自测 | `tests.test_report_audit_m2_w4.W4Tests.test_PAUSE_06_resume_does_not_unlock_cancelled_blocked_or_completed_jobs` | 业务断言失败 | 通过 |
| W4-08 | M2第4部分W4；第5.1/5.2自测 | `tests.test_report_audit_m2_w4.W4Tests.test_PAUSE_07_paused_run_does_not_add_attempts_calls_or_failures` | 业务断言失败 | 通过 |
| W4-09 | M2第4部分W4；第5.1/5.2自测 | `tests.test_report_audit_m2_w4.W4Tests.test_PAUSE_07_legacy_protocol_also_stops_without_spending_quota` | 业务断言失败 | 通过 |
| W4-10 | M2第4部分W4；第5.1/5.2自测 | `tests.test_report_audit_m2_w4.W4Tests.test_waiting_retry_and_expired_lease_keep_their_original_attempts_while_paused` | 业务断言失败 | 通过 |
| W4-11 | M2第4部分W4；第5.1/5.2自测 | `tests.test_report_audit_m2_w4.W4Tests.test_admin_CAS_and_unconditional_serial_updates_never_lose_a_version` | 业务断言失败 | 通过 |
| W4-12 | M2第4部分W4；第5.1/5.2自测 | `tests.test_report_audit_m2_w4.W4Tests.test_actual_ASGI_admin_control_read_patch_and_CAS_permissions` | 业务断言失败 | 通过 |
| W4-13 | M2第4部分W4；第5.1/5.2自测 | `tests.test_report_audit_m2_w4.W4Tests.test_corrupt_pause_record_fails_closed_instead_of_reloading_unpaused_defaults` | 业务断言失败 | 通过 |
| W4-14 | M2第4部分W4；第5.1/5.2自测 | `tests.test_report_audit_m2_w4.W4Tests.test_offline_runner_forces_the_new_control_directory_inside_its_sandbox` | 业务断言失败 | 通过 |
| W4-15 | M2第4部分W4；第5.1/5.2自测 | `tests.test_report_audit_m2_w4.W4Tests.test_MODE_OFF_01_existing_history_marker_recovers_once_after_create_publish_crash` | 通过：旧行为回归保护，已有守卫或语义保持，不宣称新增实现 | 通过 |
| W4-16 | M2第4部分W4；第5.1/5.2自测 | `tests.test_report_audit_m2_w4.W4Tests.test_pause_does_not_change_or_block_the_first_writer_request` | 业务断言失败 | 通过 |

前端独立用例（Node；不伪装成unittest方法）：

| 用例 | 来源 | 实际父提交 | 本提交 |
|---|---|---|---|
| PAUSE-05 frontend requires an explicit reason and sends the saved CAS version | `tests/test_report_audit_m2_w4_frontend.js` | 业务断言失败 | 通过 |
| pause UI distinguishes in-flight calls, first writing and future audit dispatch | `tests/test_report_audit_m2_w4_frontend.js` | 业务断言失败 | 通过 |
| settings loads the admin-only saved state without persisting page-load defaults | `tests/test_report_audit_m2_w4_frontend.js` | 业务断言失败 | 通过 |


## W5

证据：`.verification/postwrite-target-offline/validation/3951c910/summary.json`；父提交：`f38f61836ce4dddb511bceda4ca713b11f6b25d1`。

| 要求编号 | 原文出处 | 测试名全名 | 实际父提交结果 | 本提交结果 |
|---|---|---|---|---|
| W5-01 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5Tests.test_RANGE_DISCRETE_01_every_integer_at_all_four_population_sizes` | 业务断言失败 | 通过 |
| W5-02 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5Tests.test_RANGE_THRESHOLD_01_rough_intervals_cross_proportion_and_existence_boundaries` | 业务断言失败 | 通过 |
| W5-03 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5Tests.test_ALL_01_02_10_100_only_rough_intervals_allow_single_missing_uncertainty` | 业务断言失败 | 通过 |
| W5-04 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5Tests.test_exact_all_never_uses_the_rough_single_missing_tolerance` | 业务断言失败 | 通过 |
| W5-05 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5Tests.test_uncovered_words_are_explicitly_unevaluated_without_exceptions` | 业务断言失败 | 通过 |
| W5-06 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5Tests.test_disabled_range_preserves_objective_counts_without_threshold_claims` | 业务断言失败 | 通过 |
| W5-07 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5Tests.test_reported_count_alone_does_not_invent_range_ambiguity` | 业务断言失败 | 通过 |
| W5-08 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5Tests.test_MERGE_01_double_evaluated_retains_all_nine_conservative_results` | 业务断言失败 | 通过 |
| W5-09 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5Tests.test_MERGE_02_uncovered_or_absent_range_takes_each_actual_comparison_verdict` | 业务断言失败 | 通过 |
| W5-10 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5Tests.test_MERGE_03_04_05_06_independent_states_never_imply_support` | 业务断言失败 | 通过 |
| W5-11 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5Tests.test_missing_duplicate_and_invalid_population_never_enter_thresholds` | 业务断言失败 | 通过 |
| W5-12 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5Tests.test_RANGE_GATE_01_02_03_requires_each_independent_precondition` | 业务断言失败 | 通过 |
| W5-13 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5Tests.test_legacy_payload_fixture_covers_all_six_published_versions` | 通过：旧行为回归保护，已有守卫或语义保持，不宣称新增实现 | 通过 |
| W5-14 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5Tests.test_versioned_range_prompts_preserve_saved_custom_values_and_legacy_catalog` | 业务断言失败 | 通过 |
| W5-15 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5Tests.test_old_thresholds_and_aggregate_payload_keep_their_original_behavior` | 通过：旧行为回归保护，已有守卫或语义保持，不宣称新增实现 | 通过 |
| W5-16 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5DispatchTests.test_disabled_frozen_job_never_dispatches_scope_even_after_setting_changes` | 业务断言失败 | 通过 |
| W5-17 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5DispatchTests.test_enabled_job_uses_its_frozen_feature_after_runtime_setting_is_disabled` | 业务断言失败 | 通过 |
| W5-18 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5DispatchTests.test_old_published_rules_keep_dispatching_their_original_scope_work_when_new_switch_is_off` | 通过：旧行为回归保护，已有守卫或语义保持，不宣称新增实现 | 通过 |
| W5-19 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5DispatchTests.test_QUANT_01_02_longest_words_and_outside_words_keep_separate_rule_states` | 业务断言失败 | 通过 |
| W5-20 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5RevisionTests.test_off_to_on_requires_new_revision_and_preserves_old_job_bytes` | 业务断言失败 | 通过 |
| W5-21 | M2第4部分W5；第5.1/5.2自测 | `tests.test_report_audit_m2_w5.W5RevisionTests.test_old_quantity_revision_to_new_rule_keeps_original_c_quantity_and_population` | 业务断言失败 | 通过 |

前端独立用例（Node；不伪装成unittest方法）：

| 用例 | 来源 | 实际父提交 | 本提交 |
|---|---|---|---|
| B16 disabled range is visibly unevaluated rather than genuine ambiguity or support | `tests/test_report_audit_m2_w5_frontend.js` | 业务断言失败 | 通过 |
| B16 uncovered, material-missing, execution-incomplete and genuine ambiguity remain separate | `tests/test_report_audit_m2_w5_frontend.js` | 业务断言失败 | 通过 |
| unevaluated range cannot hide an independently established meaning or citation problem | `tests/test_report_audit_m2_w5_frontend.js` | 业务断言失败 | 通过 |
| bounded-material support is attached to its source nature, not every verdict | `tests/test_report_audit_m2_w5_frontend.js` | 业务断言失败 | 通过 |
| old published review payloads retain their original presentation contract | `tests/test_report_audit_m2_w5_frontend.js` | 通过：旧界面回归保护 | 通过 |
| disabled range keeps D3 delivery gaps and comparison non-evaluation explicit | `tests/test_report_audit_m2_w5_frontend.js` | 业务断言失败 | 通过 |


## W6

证据：`.verification/postwrite-target-offline/validation/052d7030/summary.json`；父提交：`4b1ebf4fec444749160ff00ece15ba6092dcd344`。

| 要求编号 | 原文出处 | 测试名全名 | 实际父提交结果 | 本提交结果 |
|---|---|---|---|---|
| W6-01 | M2第4部分W6；第5.1/5.2自测 | `tests.test_report_audit_m2_w6.DeliveryMatrixTests.test_24_behavior_groups_keep_exact_old_clause_tracking_and_nonempty_status` | 业务断言失败 | 通过 |
| W6-02 | M2第4部分W6；第5.1/5.2自测 | `tests.test_report_audit_m2_w6.DeliveryMatrixTests.test_every_referenced_full_test_name_is_resolvable_to_one_real_unittest` | 业务断言失败 | 通过 |
| W6-03 | M2第4部分W6；第5.1/5.2自测 | `tests.test_report_audit_m2_w6.DeliveryMatrixTests.test_case_index_is_complete_and_uses_actual_commit_ids` | 业务断言失败 | 通过 |
| W6-04 | M2第4部分W6；第5.1/5.2自测 | `tests.test_report_audit_m2_w6.DeliveryMatrixTests.test_removed_referenced_method_is_detected_without_running_other_suites` | 业务断言失败 | 通过 |
| W6-05 | M2第4部分W6；第5.1/5.2自测 | `tests.test_report_audit_m2_w6.DeliveryMatrixTests.test_24_row_guard_is_independent_of_matching_old_tracking_rows` | 业务断言失败 | 通过 |
| W6-06 | M2第4部分W6；第5.1/5.2自测 | `tests.test_report_audit_m2_w6.DeliveryMatrixTests.test_missing_acceptance_case_is_rejected_even_with_all_behavior_rows` | 业务断言失败 | 通过 |


## W7

本提交完整运行及实际父源码对照见本地m2-final-delivery.json；父提交不含本项两份总交接文档，文档缺失是业务断言失败，不是导入错误。

| 要求编号 | 原文出处 | 测试名全名 | 实际父提交结果 | 本提交结果 |
|---|---|---|---|---|
| W7-01 | M2第4部分W7；第5部分；第7部分交付物 | `tests.test_report_audit_m2_w7.FinalDeliveryTests.test_all_work_items_have_individual_requirement_tables_and_explicit_no_go_boundaries` | 业务断言失败 | 通过 |
| W7-02 | M2第4部分W7；第5部分；第7部分交付物 | `tests.test_report_audit_m2_w7.FinalDeliveryTests.test_every_requirement_references_a_real_method_and_states_its_actual_parent_outcome` | 业务断言失败 | 通过 |
| W7-03 | M2第4部分W7；第5部分；第7部分交付物 | `tests.test_report_audit_m2_w7.FinalDeliveryTests.test_past_evidence_is_offline_passed_and_matches_its_own_commit_readback` | 业务断言失败 | 通过 |
| W7-04 | M2第4部分W7；第5部分；第7部分交付物 | `tests.test_report_audit_m2_w7.FinalDeliveryTests.test_offline_summary_cannot_hide_http_data_model_or_source_changes` | 业务断言失败 | 通过 |

## 证据解释

父提交失败记录含subTest，因此记录数可能大于方法数。每项错误数为0；新增文件或版本不存在时用明确业务断言，不把ImportError/语法错误当作通过证据。三处以上单点变异的具体文件、行号、改法及失败方法位于各项m2-*-cases/mutation-*/。

W0的8项旧守卫保护、W1缓存的已有工具/守卫、W2普通报告行为、W4原待挂载恢复、W5旧协议行为均明确允许父提交通过；完整名单以各项parent/result.json为准。W5含6个旧协议的完整冻结、请求、契约、计算、范围和聚合payload对照；W1另有实际未缓存/缓存任务文件逐字节及三个哈希对照。

真实模型原意质量、正式范围验收、生产关停和断电不在“本提交通过”含义内；对应人工/真实项目仍在D7及总交接标为未执行。

## M2复验补修说明

原W7证据对账方法在N2补修中改为合成summary/readback的算法验证，不再代表默认回归已读取本机历史证据。实际对账移至显式交付检查脚本，缺失报失败，不skip。原各项父提交结果仍为当时记录；N1/N2新增方法、实际父对照、变异及干净检出结果见docs/report-audit-m2-review-fixes.md。

N1补修使用共用目标契约提示词选择器；版本化正文、自定义值、冻结A和旧任务保护的具体测试与复现命令见docs/report-audit-m2-review-fixes.md。补修保持独立提交，整体NO-GO不变。
