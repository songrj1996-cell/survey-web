# M2 N3 两项测试保护交接

用户批准3文件、隔离验证及自测通过后单独提交一个commit。复用codex/bugfix-postwrite-m2-review；父基线693ae7c8be5c947ca276356f74552d7da4d71d0b。原main、M2及N1/N2成果不变；执行最新main的RULES，未同步主干或修改规则文件。

## 范围与需求—测试对应

本轮只补现存保护的测试，不改生产逻辑、提示词、配置或前端。N1/N2已获Claude复验通过；N3仍待本次自测及独立复验。

| 需求 | tests.test_report_audit_m2_n3中的具体方法 | 断言 |
|---|---|---|
| W2a：已保存协议但尚无job的报告重命名 | PendingRenameTests.test_N3_pending_protocol_without_job_preserves_history_and_session_body | v1.2/v1.3；真实历史改名入口、会话镜像；标题改变，正文、哈希、冻结输入、待挂载标记不变，无job被提前创建 |
| W2a：顶层平面记录 | PendingRenameTests.test_N3_flat_protocol_without_job_preserves_body | 无版本列表的分支仍以协议保护正文 |
| W2a：随后挂载 | PendingRenameTests.test_N3_pending_rename_can_later_create_publish_and_bind_original_job | 改名后原正文建job，真实发布/绑定入口通过；账本及调用为空 |
| W3b：已有非空分类不得补写替换 | SupplementGuardTests.test_N3_difference_plan_rejects_each_nonempty_classification_but_allows_missing_null_empty | 数字/量词/身份/主次四字段的非空列表拒绝；缺失、null、空列表仍可登记合法待补计划，输入不变 |
| W3b：原生修订入口副作用 | SupplementGuardTests.test_N3_native_revision_rejects_existing_identity_without_any_persisted_change | 已经真实校验的合成C身份分类非空；管理员修订入口拒绝后历史/旧job字节不变，无新修订及job |

四字段单元检查只证明差异计划的非空守卫，不冒充四种完整任务；原生修订路径用既有W3夹具和假collect走完整本地登记/核验。未修改或降低既有测试断言，不继承旧测试类以重复计数。

## 验收与复现

这是测试补强：同一套新测试覆盖到实际父提交后应通过，不能把父版本没有生产缺陷强行写成失败。仅N3的parent判据采用零失败零错误且确实执行测试；N1/N2等原有父对照规则保留。

两处隔离变异：

1. app/services/report_history.py中将“协议属于TARGET_PROTOCOLS或有job_id”改成“仅有job_id”；新W2a断言必须失败。
2. app/services/report_audit_revisions.py中移除“field in item and item[field] not in (None,[])”拦截；新W3b断言必须失败。

副本保留完整源码manifest、精确变异位置、相同测试SHA、实际加载模块路径、退出码、业务失败及错误列表。导入/语法错误或未执行测试不算抓住变异。不对主工作树生产文件做任何变异。

提交前：`python -B scripts/run_report_audit_offline_tests.py --suite related --checks --frontend --m2-evidence n3 --evidence-parent 693ae7c8be5c947ca276356f74552d7da4d71d0b`。

定向：`python -B scripts/run_report_audit_offline_tests.py --suite m2-n3 --m2-evidence n3 --evidence-parent 693ae7c8be5c947ca276356f74552d7da4d71d0b`。

提交后：准确提交的干净克隆执行`--suite related --checks --frontend --m2-evidence n3 --evidence-subject HEAD`。不复制.env或旧.verification。Windows路径长度需要时，将克隆validation目录链接到本工作树validation/n3-clone-evidence/；调用前只令r.EVIDENCE=r.EVIDENCE.resolve()，源码和guard不变。

验收产物在.verification/postwrite-target-offline/validation/本轮独立目录，临时脚本n3-tools/，克隆n3-clean/，克隆证据n3-clone-evidence/。DATA_DIR、临时目录、日志、提示词、历史和核验存储先隔离再导入业务；假collect之外真实HTTP拦截。真实调用、模型token、真实数据读取及未预期拦截应为0。不启动应用、不导入app.main、不操作真实data/。

定向自测1ed95e60通过：38项（含5项N3和33项隔离/集成测试），失败/错误/跳过均0；实际父提交运行相同5项新测试，失败/错误0；协议保护变异触发6个业务失败，非空分类守卫变异触发5个业务失败，均错误0。首轮0e385e0d的“字段缺失”夹具误将整个条目设为空对象，触发更早的条目校验；已补条目编号而保留目标字段缺失，原失败证据保留，无生产改动。之后仅清除一个未使用导入；完整最终回归会重新验证最终测试摘要。

首轮完整回归2bbf357e执行1022项，1项既有test_transient_atomic_replace_retries_same_file_without_repeating_work出现替换计数4而非3，错误0；N3、父对照、两处变异、155项Node、分层/编译/隔离检查均通过。该项单独复跑通过；原因未确认，不修改其断言或生产重试逻辑，保留失败记录并完整复跑。此观察与先前F5日志计数波动分别记录，不将它们推定为同一根因。

完整回归及提交后克隆验收结果以源码一致的summary.json、commit-readback.json及n3-tools/delivery.json为准；提交哈希以交接JSON为准，避免把提交号写回自身造成摘要失配。失败记录保留，不用后续通过覆盖。

## 质量、速度与边界

暂未发现对报告准确性、完整性、主题覆盖、引用可靠性或生成耗时/调用/重试/超时的直接影响，依据是生产文件不变，且定向自测和精确变异确认现有保护及正确补字段路径可执行。夹具漏检仍有间接风险，以真实入口、持久化字节和精确变异控制；不等于真实模型质量证明。验收耗时增加，属于开发验证，不计入报告生成耗时。

零真实模型调用；未合入、推送、部署或启用范围开关。N4、N5及既有F5偶发日志计数调查不纳入。原U01–U08和v136范围开关关闭时省略精确范围词失配检查的取舍保留；真实规模/真实模型门禁未完成，整体NO-GO。将来获准合入顺序为M1链及补修、M2、N1/N2、N3；必须对准确main再验。共享离线运行器若在其他分支也被修改，未来合并需逐项审计；本轮不做同步。需要回退时仅回退N3独立提交，须另获Git写授权。
