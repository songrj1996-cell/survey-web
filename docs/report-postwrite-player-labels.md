# 玩家编号写作规则：v1.3预置批次

日期：2026-11-12。状态：修改与离线验证完成，待批准独立提交；整体仍为 **NO-GO**。

基线：`34492d8f402cd2df634ef6c7031e2866162c27dd`；分支：`codex/feature-postwrite-player-labels`。
工作树：`C:\Users\admin\.codex\worktrees\postwrite-player-labels\survey-web`。

依据：桌面《报告核验目标模式-玩家编号写作规则批次要求.md》及本轮用户对精确9文件方案的“批准”。
方案明确包含 packing 四类字符串编号比较的修复、部署敏感文件 `app/core/config.py` 的提醒、隔离测试与输出目录；**不包含 commit、合入、推送、部署、真实数据操作或真实模型调用**。

## 1. 实施边界与接入状态

选择 **B：平台提供现成标签，每位玩家仅一次**。`source_row=6` 对应 `R006`，`source_row=1000` 对应 `R1000`；表头仍是第1行，第一位受访者为 `R002`。重复账号和空白行不改变物理行身份。

这是一批 v1.3 **预置接口**，当前生产入口不启用新规则：

- 只有显式 `freeze_inputs(source, target_protocol="postwrite-target-v1.3")` 才冻结新标签元数据。
- `survey_service.py` 当前新建任务仍调用 `freeze_postwrite_inputs(sess)`，不传新协议；`app/schemas/report_audit.py` 的 `TARGET_PROTOCOL` 仍是 v1.2，文件未改。
- 提示词按冻结的编号契约选择；packing 只有显式传入 `player_label_protocol="postwrite-target-v1.3"` 才按整数合并不同宽度。现有生产调用未传此参数。
- 正式创建 v1.3 核验任务、贯通协议路由及 packing 参数，是后续协议骨架批次的工作，须另行申请；本批没有完成或启用整个 v1.3 核验协议。
- 新提示词键独立于原47项可编辑目录，避免改变旧目录与自定义内容；本批没有新增管理员编辑入口。后续如需开放管理，另列申请。

本批不实施 D1/D2/D3，不改受访者单位表、主次词表，不启用格式诊断，不处理访谈 P1/S1，不改写冻结正文，不增加模型轮次或自动重写。

## 2. 精确文件清单

| 文件（相对本工作树） | 改动与原因 |
|---|---|
| `app/core/config.py` | 增加独立 v1.3 编号要求和 writer 默认值，替换新默认值的第3条；保留原有来源代码、独立案例段落及其他写作要求。**此修改会影响部署或运行环境**，该提醒已随本批申请获准；未执行部署。 |
| `app/storage/prompts.py` | 增加独立版本默认键 `postwrite_v13_writer_system`；读取时保留旧键、自定义键与文件字节，不为读取写入新键。 |
| `app/services/report_postwrite_inputs.py` | 显式新协议冻结标签表、契约与独立指纹；校验后仅投影到 writer 输入，保留原 packet。 |
| `app/services/report_postwrite_pipeline.py` | writer 使用冻结标签；旧请求字节保持，旧全流程复用已校验 packet，避免为投影额外重复整包校验。 |
| `app/services/survey_service.py` | 从冻结契约选择 writer 提示词；当前入口仍走原冻结调用，恢复仍沿用保存的提示词。 |
| `app/services/report_audit_packing.py` | 单列获准修复：个人游戏值、胜率、减扣百分比的 original/target/citation 编号集合，以及个人数量判断，将 `R6`、`R006` 在新分支视为同一行；旧分支保留字符串行为。 |
| `tests/test_report_postwrite_player_labels.py`（新增） | 13项合成对抗测试及 A/B 输入测算；不补丁伪造被测函数结论。 |
| `scripts/run_report_audit_offline_tests.py` | 纳入定向与回归测试、源码哈希和输入测算，沿用隔离与网络拦截。 |
| `docs/report-postwrite-player-labels.md`（新增） | 本说明、实际验证与影响边界。 |

没有修改任何既有测试断言；没有增加第三方依赖。`config.py`、`survey_service.py`、`prompts.py` 等是共享文件，后续合入前须检查其他任务的新改动；本批基于34492d8，未把当前 main 同步到本分支。

## 3. 素材、指纹与恢复

| 层级 | 新契约内容 | 旧任务行为 |
|---|---|---|
| 原素材包 | `postwrite_packet` 与 `packet_fingerprint` 均不变；原题、原答、ref、source_row、player 不改 | 字段、指纹及 writer 请求保持 |
| 冻结快照外围 | 新增 `writer_target_protocol`、`writer_label_contract="player-report-labels-v1"`、`writer_player_labels`、`writer_player_labels_fingerprint` | 无这些字段；默认冻结结果与显式 v1.2 一致 |
| 标签表 | `P00006: {source_row: 6, report_label: "R006"}`；按全部物理玩家行生成，包括空白回答行 | 不新增 |
| writer 投影 | 一次附加 `player_report_labels: {P00006: {report_label: "R006"}}`；不在每条 source unit 重复标签 | 不附加 |
| 运行/请求身份 | 新快照整体哈希、`run_identity` 和 writer 请求哈希有意变化，避免新旧检查点混用 | 旧字节与旧哈希口径不变 |

恢复读取保存的表、提示词、正文与账本；不以当前默认提示词替换。标签表改字、缺行、行号错配、未知/部分契约、来源冲突，即使重算标签指纹也拒绝 writer 投影。删除整组新元数据以降级旧路径时，既有新检查点的运行身份不匹配，不能续跑。

契约 v1 的格式固定为 `R{source_row:03d}`。未来改变格式须另立契约并保留旧契约读取，不能直接更改这一契约的解释。

旧 writer 默认值与34492d8的 SHA-256 对照通过：

- `DEFAULT_POSTWRITE_WRITER`：`28631ba2df56408fc23019b4f4431e96cb370b841dcd6d43bd70f6df654f8c13`
- `DEFAULT_POSTWRITE_WRITER_V1`：`7f08cf579022b0354a4e47330f53e9a3dbf01a00d1d0844570f6871ec111ebc3`

新提示词示范 `R006认为`、`典型玩家案例｜R006：`、`R006、R042认为`，不再示范编号后接“玩家”；禁止未补零、账号代码和把编号当数量。模型仍可能写偏；保存原样，不补写或重写。

## 4. 离线输入测算

比较 A（紧凑提示词，模型换算）、B每来源（每条回答带标签）与 B每玩家（本次实现）。A/B保留共同的来源/案例表达约束，B两种投影使用对应字段名提示；统计 **system/user content 字符数之和**，token 代理为 `ceil(UTF-8字节数/4)`。它不是模型 tokenizer、计费 token 或运行延迟。

现有纯合成 `packet_fixture()` 加三份保存的 A 请求，只读原文件；S003–S005用于规模测算，没有写入对应样本的业务特例，也没有重放真实模型。原请求位于既有 `postwrite-target-v12` 工作树 `.verification/report-audit-target-v12/approved-A-live-01/<编号>/request.json`。

最终数值及逐文件源哈希见第6节最终证据中的 `player-labels/input-measurement.json`。下表每个增量单元为“字符 / token代理”，均包含提示词差异。

| 夹具 | 来源/玩家数 | 旧token代理 | A增量 | B每来源增量 | B每玩家增量（本次） |
|---|---:|---:|---:|---:|---:|
| 合成测试 | 6 / 3 | 1,555 | +29 / +19 | +326 / +149 | +328 / +149 |
| S003 | 735 / 78 | 111,580 | +29 / +19 | +17,822 / +4,523 | +3,028 / +824 |
| S004 | 1,485 / 109 | 243,018 | +29 / +20 | +35,822 / +9,024 | +4,144 / +1,103 |
| S005 | 1,680 / 120 | 260,730 | +29 / +19 | +40,502 / +10,193 | +4,540 / +1,202 |

本次B每玩家的 token 代理增幅分别为9.582%、0.738%、0.454%、0.461%；后三份仅代表现有三份大夹具。早期申请使用较短草案的增量，最终提示词补全约束后以本表为准。

选择理由：B消除模型自行换算步骤；每玩家一次在三份大夹具中显著少于每来源重复输入。小夹具只有6条来源/3个玩家，映射容器开销可能使两者字符数相近，不能据此保证所有规模下节省。空白行多而有效回答少时，表仍覆盖完整玩家目录，增量比例可能更高。

## 5. 测试与需求对应

下表均位于 `tests.test_report_postwrite_player_labels`，类内方法名完整列出；最终结果应以第6节日志为准。

| 类 | 测试方法 | 验证内容 |
|---|---|---|
| `PlayerLabelContracts` | `test_labels_use_physical_rows_once_per_player_and_leave_packet_hash_unchanged` | 同账号仍分行、每玩家一次、原包/指纹不变、新运行身份不同 |
| 同上 | `test_blank_rows_and_rows_over_999_are_not_renumbered` | 空白行不压缩、R006/R1000、无表头R001 |
| 同上 | `test_corrupt_or_conflicting_new_labels_fail_before_writer_dispatch` | 改字/缺行/错行/未知或部分契约/来源冲突失败，不能靠重算指纹绕过 |
| 同上 | `test_existing_identity_and_registration_parsers_keep_mixed_width_and_large_rows` | 未改动的真实身份与登记函数识别混合宽度、R1000 |
| 同上 | `test_legacy_payload_identity_and_prompt_bytes_are_preserved` | 旧请求字节/哈希、旧提示词基线摘要、新提示词规则及其他段落保持 |
| 同上 | `test_versioned_prompt_read_preserves_old_catalog_and_both_custom_prompts` | 旧47项目录、旧/新自定义值及提示词文件字节不被读取覆盖 |
| 同上 | `test_new_writer_input_does_not_change_existing_v12_route_or_schema_default` | 当前协议仍v1.2、默认不含新契约 |
| `PlayerLabelPacking` | `test_mixed_width_personal_values_reach_admission_only_in_explicit_new_branch` | 真实 admit_item：旧分支保持拒绝，新分支通过；固定正文/来源不改 |
| 同上 | `test_all_actor_sets_use_integer_identity_without_exempting_other_people_or_counts` | 三类编号集合归一；他人编号、混合真实人数不能豁免；R1000 |
| 同上 | `test_citation_actor_sets_and_legacy_personal_count_are_width_independent_only_when_opted_in` | 引文编号和个人数量守卫只在显式新分支归一 |
| `PlayerLabelWriterFlow` | `test_existing_service_entry_keeps_legacy_writer_request_and_freeze_arguments` | 真实 service 入口仍旧冻结参数、旧 writer 输入与开篇要求 |
| 同上 | `test_actual_writer_copies_frozen_table_once_and_keeps_output_verbatim` | 真实 writer 调度仅一次合成 collector；错误编号正文原样保存；请求哈希可核对 |
| 同上 | `test_saved_run_recovery_reuses_prompt_table_hash_and_ledger_after_config_changes` | 真实 pipeline 登记中断及 RunStore 保存/加载；恢复不重写、旧默认改变不替换快照；取消请求用量未知仍有预留；删新元数据不能混用检查点 |

需求验收项1、2、5中的 D1 单位豁免（R006、R006玩家、R6玩家不命中，而6人、6位玩家及“共 R006 人”仍走单位规则）**未实施、未判通过**，留待批次4。本批测试个人游戏值的 packing 守卫，不代表 D1 单位规则已完成。

## 6. 验证证据与复验方式

最终命令（工作目录为本工作树）：

```powershell
python -B scripts/run_report_audit_offline_tests.py --suite related --checks --player-label-fixtures C:/Users/admin/.codex/worktrees/postwrite-target-v12/survey-web/.verification/report-audit-target-v12/approved-A-live-01
```

最终证据目录：`.verification/postwrite-target-offline/validation/9fda216e/`。

最终结果：**717/717通过，失败0、错误0、跳过0**；总验收耗时92.581秒，测试日志计时88.128秒。分层、app及相关Python编译、夹具不变、源码验证期间不变、证据完整性均通过。

| 测试模块（`tests.`前缀） | 通过数 |
|---|---:|
| `test_report_audit_offline_isolation` | 16 |
| `test_report_audit_target_integration` | 17 |
| `test_report_audit_target_contracts` | 122 |
| `test_report_audit_target_packing` | 143 |
| `test_report_audit_target_jobs` | 188 |
| `test_report_versions` | 34 |
| `test_report_postwrite_flow` | 95 |
| `test_user_llm_usage` | 25 |
| `test_report_audit_v13_offline_measure` | 5 |
| `test_report_postwrite_player_labels`（本批新增） | 13 |
| `test_prompt_settings` | 21 |
| `test_report_postwrite_audit` | 38 |

正常验收：真实HTTP请求0、真实数据读取尝试0、真实模型调用/token 0、非预期阻断0。五类故意负控均如期阻断并通过证据核对；14份守卫记录区分9次正常执行和5次负控执行。
此前定向验收 `03a8fa52` 为104项全通过；第一次完整回归 `130322a7` 为717项全通过。后者的 A 测算尚未补齐共同案例约束；生产代码与最终版相同，最终版另行保存测算与源码摘要，旧证据保留。

日志 `tests.log` 保存逐测试结果；`summary.json` 保存模块计数、源码SHA-256、分层/compileall、守卫与来源不变检查；`player-labels/input-measurement.json` 保存最终 A/B 数值及原请求SHA-256；`player-labels/final-handoff.json` 保存本批9文件清单、最终读回摘要和当前源码与测试摘要相符的核对。这些本地验收产物被忽略，不混入本批提交；本说明与测试/测算入口可供复现。

真实调用被隔离守卫阻断，合成 collector 的测试用量不代表真实账单。负控会故意触发2次HTTP、3次真实数据访问尝试并阻断，与正常验收计数分列。Python audit hooks/HTTPX 守卫并非操作系统沙箱，不能据此宣称已验证所有进程边界。

未改前端，本批没有重跑 Node 或浏览器验收；此前浏览器结果不能冒充本批新增验收。未启动应用服务、未导入应用启动入口、未访问真实 data、未做真实模型质量/速度测试。

## 7. 报告质量和速度影响

| 维度 | 发生情况、依据与限制 |
|---|---|
| 编号/引用准确性 | 合成对抗测试中暂未发现表生成错配、不同宽度误认或旧哈希改变；但模型可能照抄错人、改标签或漏编号，仍需原有独立核验，不能由“有标签”推导身份正确。 |
| 叙述自然度、完整性与主题覆盖 | 新提示词要求更细，可能占用模型注意力或改变案例语气；其余写作要求保留，但缺真实模型对照，**证据不足，无法判断**影响程度。**稳定性改善证据不足，无法判断**。 |
| 旧协议质量 | 默认冻结、writer请求、提示词快照及恢复有回归保护；旧packing字符串行为有意保留。离线范围暂未发现直接行为影响，不保证所有历史真实任务结果相同。 |
| 输入与本地处理 | 显式新分支必然增加标签表输入及O(玩家数)的生成/验证/持久化开销。具体规模见测算，小样本比例不外推；旧分支不附表。 |
| 模型次数、重试与超时 | 不增加阶段、逻辑调用或自动重写；writer实测仅一次合成collector。增加输入可能挤占上下文或延长首字/总耗时，接近容量或超时边界时可能失败/触发既有备用机制；无真实服务数据，概率和耗时证据不足。 |
| 文档/测试/测算 | 不进入业务执行路径，暂未发现对报告质量或生成速度的直接影响。离线测试运行时长不是报告生成耗时。 |

## 8. 后续验证与交付门禁

- 本批代码/静态验收通过不等于真实写作稳定性通过，整体保持 NO-GO。
- 如用户另行批准真实模型小样本：先确认样本脱敏、计费口径、模型/输出上限/预算与停止条件；同素材对照旧规则、A和B，记录编号完全合规率、身份对应错误、数量误写、案例自然度/覆盖及真实用量/耗时。具体样本量和预算届时另行申请，本批不执行。
- F1–F6既有未验证项仍保留：生产关停宽限配置、`recover_pending_target_audits()` 中断取消安全性、真实 POSIX/断电持久性及长正文DOM性能，本批未验证或修复。
- 尚未提交；待本批独立 commit 的单独批准。提交后交付提交号和本文件，供 Claude 复验；通过并经用户同意后再申请下一批。
- 未合入、未推送、未部署。回退预案为不接入新契约；若未来已合入，则经另行授权回退本批提交，旧数据不迁移、不重算。
