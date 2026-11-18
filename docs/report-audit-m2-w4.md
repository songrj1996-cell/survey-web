# M2 W4：模式关闭语义与管理员全局暂停

用户已批准 W0–W7、D-1～D-6 及各项通过后分别提交。本项实际父提交：`7acb5af0cba77651c1847bde0164f54b4c95019a`。生产 NO-GO，未启用总模式或范围开关。

## 范围与已核实事实

十二个授权文件：`app/core/config.py`、`.env.example`、`app/schemas/report_audit.py`、`app/services/report_audit_jobs.py`、`app/routers/settings_api.py`、`static/js/features/settings.js`、`scripts/run_report_audit_offline_tests.py`；新增 `app/storage/report_audit_control.py`、`app/services/report_audit_control.py`、`tests/test_report_audit_m2_w4.py`、`tests/test_report_audit_m2_w4_frontend.js`、本文档。不修改既有测试断言。

M2 要求 W4.1 的六项事实已逐项复核：

1. 目标模式待挂载标记存在，随历史版本正文保存；判据为 `protocol in TARGET_PROTOCOLS`、有 writer_run_id、无 job_id。目标历史条目分支为一次原子写。
2. `recover_pending_target_audits` 已扫描历史并补建、发布；协调器按原租约周期调用。
3. `REPORT_AUDIT_TARGET_ENABLED` 启动时读取，仅影响新报告入口选择；没有运行时关闭时间记录。
4. 恢复与协调器不因总模式关闭停止旧任务恢复；创建 ID 和 JobStore.create 保证同一版本补建幂等。未找到另一条关闭后仍可写新标记的公共入口，因此按 D-2 不增加关闭时间。
5. 原来没有管理员目标核验暂停状态。本次新增独立控制记录，不放入普通 app_settings.json 的整份覆盖写中。
6. 非 target_id 分支先写会话、再写历史的已有窗口仍存在。只有会话有标记、历史尚未保存时不会由历史扫描恢复；本项仅报告，不修。MODE-OFF-01 的持久保存资格明确为已经写入历史版本。

配置及 `.env.example` 是批准中已标明的运行环境修改：新增 `REPORT_AUDIT_CONTROL_DIR`，空值使用 DATA_DIR/report_audit_control。测试运行器强制把这个目录覆盖到本次沙箱，不能继承用户环境指向真实控制记录。原总模式默认关闭，未修改真实 .env。

## 实现语义

- 控制记录通过既有原子 JobStore 单独保存，含 paused、操作者、北京时间、原因和递增 change_version。现有记录优先；损坏记录拒绝派发，不按默认值解除暂停。
- GET/PATCH 均在服务器沿用 `_require_admin`；服务再用 `_is_admin` 检查。PATCH 必须有原因及正确的 CAS 版本，旧页面不会覆盖新状态。
- 暂停作用于 TARGET_PROTOCOLS 的 C、补充 A、B，包括旧 v1.2、新 v1.3 及修订 job。首次正文写作及其他非目标流程不接入这个暂停。
- 统一入口 `_invoke` 在取得实际槽位后，于实际派发协程内重新检查，并与管理员写入串行化；检查至调用 collector 之间无 await。通过该检查前不预扣尝试、不建立调用记录。等待槽位的工作可以退出等待且清理自己的排队记录。
- 暂停不取消在途请求，既有返回和实际用量继续保存；完成当前在途组后保持 queued，不把暂停写成失败、超时或执行已结束。
- 协调器可继续恢复、挂载、保存状态，但不调度新的模型工作。暂停前尚未认领的过期租约保留到明确恢复，不借暂停抢租约或重发。
- 恢复仅撤销全局暂停，不改 job 的取消/阻塞状态，不重跑完成项，不解除凭证/能力约束，也不重置纠正预算。
- 管理界面只读取已保存状态；必须填原因明确提交。丢失保存响应时不自动重试或按默认值回滚，提供刷新已保存状态的入口。

## 需求—测试对照

全名前缀为 `tests.test_report_audit_m2_w4.W4Tests.`。

| 要求 | 方法 | 父提交口径 |
|---|---|---|
| PAUSE-01 三类统一入口无新派发 | `test_PAUSE_01_each_real_C_A_B_entry_makes_no_new_dispatch` | 新暂停能力缺失，业务失败 |
| PAUSE-02 在途返回保存 | `test_PAUSE_02_inflight_response_is_saved_after_pause` | 业务失败 |
| PAUSE-03 取槽后暂停 | `test_PAUSE_03_pause_after_real_slot_acquisition_cannot_dispatch_or_charge` | 业务失败 |
| PAUSE-03 多任务真实槽位竞争 | `test_PAUSE_03_multiple_actual_slot_waiters_cannot_cross_the_pause` | 业务失败 |
| PAUSE-04 真实 spawn 重载 | `test_PAUSE_04_actual_process_reload_keeps_saved_pause` | 业务失败 |
| PAUSE-05 服务权限及记录字段 | `test_PAUSE_05_nonadmin_cannot_pause_or_resume_even_in_local_mode` | 业务失败 |
| PAUSE-06 只恢复未完成 | `test_PAUSE_06_resume_does_not_unlock_cancelled_blocked_or_completed_jobs` | 业务失败；完成项由真实合成 C/B 流程形成 |
| PAUSE-07 无新尝试/调用/失败 | `test_PAUSE_07_paused_run_does_not_add_attempts_calls_or_failures` | 业务失败 |
| PAUSE-07 旧 v1.2 同样暂停 | `test_PAUSE_07_legacy_protocol_also_stops_without_spending_quota` | 业务失败 |
| waiting_retry 与过期租约交叉 | `test_waiting_retry_and_expired_lease_keep_their_original_attempts_while_paused` | 业务失败 |
| 并发版本递增、陈旧 CAS | `test_admin_CAS_and_unconditional_serial_updates_never_lose_a_version` | 业务失败 |
| 实际 ASGI 管理员接口 | `test_actual_ASGI_admin_control_read_patch_and_CAS_permissions` | 原接口 404，业务状态断言失败 |
| 损坏持久记录不得默认恢复 | `test_corrupt_pause_record_fails_closed_instead_of_reloading_unpaused_defaults` | 业务失败 |
| 新持久目录的离线隔离 | `test_offline_runner_forces_the_new_control_directory_inside_its_sandbox` | 父运行器缺隔离配置，业务断言失败 |
| 首次 A 请求不变 | `test_pause_does_not_change_or_block_the_first_writer_request` | 新暂停能力缺失，业务失败；当前比较真实请求内容/参数 |
| MODE-OFF-01 历史标记补建、崩溃及重启 | `test_MODE_OFF_01_existing_history_marker_recovers_once_after_create_publish_crash` | 通过，既有行为回归保护，不宣称新增修复 |

Node 三项具名测试覆盖原因/CAS、在途与首次写作说明、页面加载只读；真实 Chromium DOM 另验十项，含保存响应丢失不重试及 403 隐藏控件。

## 验证证据

完整命令：`python -B scripts/run_report_audit_offline_tests.py --suite related --checks --frontend --m2-evidence w4`。最终证据目录为 `.verification/postwrite-target-offline/validation/07ae927a/`，提交前核对汇总及 59 个源码哈希；提交后写 commit-readback.json。

最终 964 项 Python、149 项 Node 全通过；W4 专项 16 方法通过。父提交 15 方法业务失败、MODE-OFF-01 既有行为保护通过，错误 0。五个变异分别产生 6、2、10、1、1 条失败记录，均为业务断言，错误 0。分层、编译、源码不变与隔离证据完整性全部通过。真实 DOM 十项通过，两个真实 spawn 重载场景分别覆盖暂停记录与历史补挂载。

五个独立变异：去管理员守卫、去实际派发时暂停检查、忽略已保存状态、去认领前暂停返回、损坏状态按默认恢复。每个只改一个判断，要求业务失败、错误 0。

历史证据保留：`1e82296b` 首轮 46 Python/149 Node 及分层/编译/隔离通过；`bd4cc453` 完整 963 Python/149 Node 全通过，但忽略暂停的变异使等待重试测试超时，被记录为测试错误，未作为最终通过证据。已将该负测的超时明确转为业务失败，并补新目录隔离检查；当前测试不放宽暂停行为要求。

浏览器十项结果在 `dc49e471/m2-w4-browser/browser-result.json`；使用实际 settings 函数、真实 DOM、合成 API，无真实后端启动。静态服务仅绑定 127.0.0.1，已停止。

正常验证真实 HTTP、真实数据访问、真实模型 token 均 0；隔离负控的故意拦截另计。没有真实暂停、恢复、模式启用、合入、推送、部署或真实 data/ 操作。

## 影响、核实和未处理项

质量：暂停不改正文、固定材料或已有结果；在途保存及旧协议回归通过。暂停期间核验延后，未完成提示仍须人工理解。速度：暂停时必然增加等待；恢复仍受原队列、权限和能力限制。新增状态读取/文件锁有本地开销，未做真实规模计时，不承诺恢复即完成。首版仍按单进程协调器约束，不据离线并发/重载测试宣称分布式生产保证。

按要求顺带核实提示词编辑：`report_audit` 版本化 C/B key 位于 VERSIONED_POSTWRITE_PROMPTS，未进入 DEFAULT_PROMPTS；settings_service.get_all_prompts/update_prompt 只处理后者，所以现有管理页面不可编辑这些版本化 key。此项只报告，未扩充编辑权限或覆盖旧自定义内容。

另记录既有 UI 缺口：job_view 未返回 protocol_contract，前端旧 v1.3.3–v1.3.5 的按版本身份/量词提示可能不启用；旧版本修复未授权，本项未修改。W5 新版本所需信息按 W5 范围提供。生产关停宽限、恢复扫描被取消、真实 C/B 稳定性、断电持久性与长正文性能继续未验。
