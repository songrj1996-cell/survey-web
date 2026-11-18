# M2 W3：平台缺陷修订重核

本项在用户一次批准的 W0–W7 范围内实施；仅离线验证，生产 NO-GO。实际父提交为 M2 移植后的 `b97071a4698d47dd16a544db7a6604a38331cfca`，不拿原 BUG 分支父提交代替。

## 文件和行为

授权十四个文件：`app/core/config.py`、`app/schemas/report_audit.py`、`app/services/report_history.py`、`app/services/report_versions.py`、`app/services/report_audit_jobs.py`、`app/routers/survey.py`、`static/js/features/report.js`、`static/js/features/report-postwrite-review.js`、`scripts/run_report_audit_offline_tests.py`，新增 `app/storage/report_audit_revisions.py`、`app/services/report_audit_revisions.py`、`tests/test_report_audit_m2_w3.py`、`tests/test_report_audit_m2_w3_frontend.js`、本文档。

配置新增由隔离 DATA_DIR 派生的 `REPORT_AUDIT_REVISIONS_DIR`，这是批准中已标明的运行环境修改。总模式开关仍关闭；不修改 `.env` 或任何真实数据。

- 发起接口和服务层分别沿用 `_require_admin`、`_is_admin`。报告所有者、survey 权限、自称开发者、无邮箱本地请求均不替代管理员身份。原报告访问、所有者绑定和后台凭证检查保留。
- 修订记录保存发起人、北京时间、缺陷编号、原因、旧 job/版本/受影响条目及任务；幂等键为历史条目、版本、来源 job、目标规则版本、缺陷编号。不能降级规则来减少检查。
- 新 `audit_revision_id` 进入 job 定位及 B 子任务快照；独立 ledger/calls。不复制旧模型结果或旧用量，不把旧未知改成 0。原报告正文、写作冻结输入、旧 report_audit 与旧 job 文件保留。
- 新 job 先处于不可调度的 `revision_prepared`；完成初始化及版本级挂载后才排队。重试初始化不会清空已有结果。版本元数据保存新旧关系；旧修订继续发布也不会抢回当前默认指针。
- (a) 字段齐全：用新协议重新执行机械结构检查，逐项核对原 C 的真实交付证据后导入登记。来源标明旧 job/条目/轮次；不伪造新 C 回执或调用。新 B 仍独立核验，不沿用旧 B 结论。
- (b) 补字段：派发前逐条保存字段、旧值、待 C 填写状态、原因、旧任务映射。平台把原条目和稳定旧编号给 C 照抄；只允许 numeric/quantifier/identity/ranking 分类字段的已登记新增。正文、target、指定来源、原引用、群体、分母、比较、必要支撑与范围均保持原值。
- 实际差异与接受条目在新 job 的同一次原子写中保存于 `audit_revision_changes`，列表接口按该记录提供实际新值；原差异计划保持不变。A 的原事后说明由服务端原样回挂，C 不能伪造 A 来源。
- 同一正文位置的既有终身纠正次数继承，不因新 job 清零；旧协议以真实逻辑派发记录保守保留旧位置次数。新账本不重记这些历史费用。
- 原 B 指定的必要支撑材料同样保留；不仅核对 C 的 required_source_refs。新原意任务不得删减旧原意任务材料，新范围任务不得改变原群体及数量口径。
- 界面默认新修订，可切回原核验并查看原因；表单只在服务端返回管理员能力时出现。旧审阅计数器与新审阅计数器分开，红标重渲染按 job/revision 身份区分。

受影响条目用于声明缺陷及批准补字段范围；新修订针对固定正文保留完整核验范围，不借选少量条目缩小群体。旧登记未齐备时不能用机械导入冒称完整；补字段也不能创造未登记观点。已用尽的纠正额度不会额外开放。

## 需求—测试对照

测试完整前缀为 `tests.test_report_audit_m2_w3.W3Tests.`。父提交没有修订能力，新功能方法必须在实际父源码加同一份测试的副本上以业务断言失败，导入/语法错误不得算证据。

| 要求 | 方法 | 父提交 | 当前 |
|---|---|---|---|
| REVISION-01：独立 job/账本、原素材与正文 | `test_REVISION_01_reuse_has_new_job_empty_ledger_and_exact_original_inputs` | 修订能力断言失败 | 通过 |
| 必填字段 | `test_REVISION_01_each_required_field_is_rejected_without_creating_a_revision` | 业务失败 | 通过 |
| REVISION-02：服务端管理员判定 | `test_REVISION_02_owner_survey_developer_and_unlogged_requests_are_denied` | 业务失败 | 通过 |
| 原所有者及素材绑定 | `test_REVISION_02_admin_still_requires_the_original_history_owner_and_frozen_materials` | 业务失败 | 通过 |
| 原接口管理员守卫 | `test_real_router_admin_guard_rejects_owner_developer_and_local_requests` | 接口能力断言失败 | 通过 |
| 实际 ASGI 路由与权限 | `test_real_ASGI_revision_route_is_available_and_nonadmin_posts_are_denied` | 原路由返回 404，业务状态断言失败 | 通过 |
| 修订原始计划不可变 | `test_revision_store_rejects_immutable_plan_replacement_without_writing` | 业务失败 | 通过 |
| 实际后台凭证检查 | `test_new_revision_real_dispatch_still_requires_its_original_owner_credential` | 业务失败 | 通过 |
| 幂等、保留旧 job | `test_revision_idempotency_and_superseded_pointer_do_not_edit_old_job_bytes` | 业务失败 | 通过 |
| REVISION-03：缺差异/保护字段 | `test_REVISION_03_no_difference_plan_and_changes_to_protected_fields_are_rejected` | 业务失败 | 通过 |
| v1.2 新分类字段计划 | `test_REVISION_03_legacy_upgrade_has_explicit_additions_and_keeps_original_packet` | 业务失败 | 通过 |
| 真实逐条 C 接收路径与实际差异 | `test_REVISION_03_actual_additive_C_receipt_is_traced_without_replacing_old_evidence` | 业务失败 | 通过 |
| 换来源/target/范围拒绝 | `test_REVISION_03_registered_change_to_source_or_target_is_rejected_per_item` | 业务失败 | 通过 |
| 空数组也不能偷补未登记字段 | `test_missing_fields_cannot_be_added_as_empty_arrays_without_their_own_plan` | 业务失败 | 通过 |
| 旧未知用量保留 | `test_unknown_old_usage_stays_unknown_and_is_not_booked_as_new_calls` | 业务失败 | 通过 |
| 终身次数继承 | `test_old_lifetime_attempt_prefixes_are_not_reset_by_a_new_revision` | 业务失败 | 通过 |
| 原 B 必要支撑不删减 | `test_reuse_keeps_original_B_material_from_declared_necessary_supports` | 业务失败 | 通过 |
| 版本重载及旧发布不抢新指针 | `test_revision_pointer_and_saved_original_writer_survive_a_native_version_reload` | 业务失败 | 通过 |

Node 文件内四项具名测试覆盖选择新旧修订、逐条差异请求、普通用户拒绝提交、红标身份区分。没有改任何既有测试断言。

## 证据和验收边界

完整命令：`python -B scripts/run_report_audit_offline_tests.py --suite related --checks --frontend --m2-evidence w3`。最终证据为 `.verification/postwrite-target-offline/validation/c09113f1/`，提交前核对准确汇总及源码哈希。此前 `873c5b54` 的 945 Python/146 Node 全通过、父提交错误 0、三处变异捕获；`10688b19` 的 946 Python/146 Node、父提交和四处变异通过。随后增加实际 ASGI 路由及不可变修订计划检查。

最终结果：948 项 Python、146 项 Node 全通过；W3 专项 18 方法通过。实际父提交 18 方法产生业务失败，错误 0；五个独立变异全部捕获，错误 0。分层、app/改动源码编译、源码不变和证据完整性均通过。53 个验证源码哈希须与提交逐一一致，提交后结果写入 `c09113f1/commit-readback.json`。

追加隔离故障注入在 `b007ee8e/revision-crash-retry.json`：新 job 初始化后、版本指针写入时注入一次存储错误，任务保持不可调度的 revision_prepared；原申请重试后复用同一 job，状态 queued，总计仅原/新两个 job，新调用/新账本均 0，旧 job 字节不变。保留错误前后完整合成 job 与日志；此项是补充核实，不替代上述父提交/变异测试。

最终五个变异各只改一个判断：管理员判定、原条目保护字段相等、差异计划不能为空、原 B 原意任务材料不得删减、修订原始快照摘要。每个都要求业务失败且错误 0，原文、行号及失败测试全名保留在各副本的 mutation.json/result.json。所有变异仅在独立副本执行。

浏览器实测九项位于 `.verification/postwrite-target-offline/validation/9f03a667/m2-w3-browser/browser-result.json`。真实 Chromium DOM 执行实际 report/review 函数；API 使用合成 stub，不冒充整站/真实修订重核。临时服务仅绑定 127.0.0.1，已停止。该页面的两个实际 UI 源码在后续 Python 测试补强中未改。

历史失败保留：首轮新增代码导入顺序及导入证明摘要错误在合成验证中发现并修正；`1b13bc1d` 虽 945 Python/146 Node 全通过，但父提交负测的断言上下文产生一个测试错误，未作为通过证据。修正测试上下文后 `873c5b54` 已证明错误 0；正式交付以最终证据为准。

质量：合成验证证明原句、原材料、旧记录、旧未知及新旧账本分离；仍可能误读新旧结论，使用独立选择和原因说明缓解。真实 C 补字段/新 B 的稳定性未验证。速度：只在管理员明确发起时增加新任务、持久快照与后续核验；新的规则校验及修订读取有成本，尚未做真实规模测量，不承诺免费或即时完成。

未调用真实模型、未操作真实 data/、未合入、未推送、未部署、未启用开关。原有生产关停、真实 C/B 输出稳定性、目录断电持久性、长 Markdown DOM 等未知项继续保留。W4 暂停接入后统一约束该新 job 的派发，无须取消在途请求。
