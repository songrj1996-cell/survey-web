# 快速总结替换实施记录

## 五步流程与方案确认

快速总结在 Step 2 保存题型、选题和调研背景，Step 3 生成、修订并确认分析方案。规划和修订沿用观点洞察的请求与分析重点规则。未选题在规划定义中标为忽略，规划样例保留原表列。单道开放题超过 500 条时停用分析重点，常规规划在填写分析思路或复用相关预设时要求完整的分析重点。

写作使用基础系统提示词与固定开篇要求。服务端按已确认方案计算 Python 统计，并冻结该方案与原始材料。快速总结页面直接进入生成，统计在冻结输入时计算。

重复上传后选择重跑，以及从历史页发起整份重写，都沿用所选基准版本的冻结方案和写作材料，直接写作并保存到原历史条目的新版本。旧的整份写作快照允许缺少方案。同版本续核沿用所选版的冻结输入和检查点。

首次新建增加规划请求与人工确认等待。修订、格式修复或模型回退可能增加请求，真实规模的端到端耗时、用量和报告质量另需实测。

## 快速总结按需核验

首次生成和整份重写均在写作与原有 Python 量表比较后保存。`report_audit.status=partial` 保持续核验兼容性，独立的 `audit_state` 表示未启动、局部完成、中断或全部完成。报告页可划选结论、核验段落或全篇，发起、停止和查看结果均在阅读页完成。历史恢复沿用原版来源、写作提示词、模型快照和检查点。管理员关闭快速入口后仍可核验既有版本。

### 登记及调用契约

| 环节 | 输入和输出 | 成功与停止条件 |
|---|---|---|
| 选区绑定 | 冻结 Markdown 的报告段落和正文原句，浏览器提交段落 ID 与所选文字 | 只有可唯一对齐的原句才能发起局部核验。标题、背景、样本说明、统计表和典型案例不进入候选。 |
| 登记 | 本轮选区所在段落或全篇未登记的可核验候选。返回原句标识及关联人数任务，或逐项说明不适用 | 每个候选有且仅有一种处置。重复、缺项、跨范围或未经绑定的人数任务使本轮停止。确无有效结论时允许显式空清单。 |
| 原意与人数 | 仅本轮目标及关联统计任务，原始回答来自该版本的冻结材料 | 完整原意检查与已复核人数任务可被下一轮复用。部分结果、歧义和失败分别保留。已完成核验可含需人工关注的问题。 |

每次手动核验总预算为 900 秒，可通过 `POSTWRITE_MANUAL_AUDIT_MAX_SECONDS` 配置。原配置的模型尝试、单次请求和累计预算仍有效。登记计划为 0 或 1 次逻辑调用，原意按待查结论分批，人数只处理未复核任务。结构不完整时在当前步骤停止，继续时复用有效进度。检查点记录本轮范围、候选数量、登记量、调用计划、逻辑调用、实际请求事件、运行时间和停止原因。用户停止直接取消本轮，使用已保存的正文和完成项恢复。

旧快速报告兼容同版本更新。旧用量若只有写作与核验合计，页面保留合计及后续新记录的用量。首次生成的正文和追问材料、同版本续核的正文、Word、PDF、Markdown 和飞书导出均独立于审阅元数据。证据导出另附冻结的原文，案例文案允许按写作契约展示意译。

### 质量、速度与证据

快速首版在用户发起手动核验前缺少 AI 风险提示。局部核验只对指定的部分结论产出判断，案例等排除区没有 AI 核验结论。分多轮发起会增加请求与保存开销，首次生成减少 AI 阶段。真实规模下的成文质量、漏登、核验耗时及端到端速度需要单独回放。

### 本轮隔离验证

- Python 定向回归 230/230 项通过，记录在 `.verification/quick-postwrite-replacement/run-gbl8v5c_/unittest.log`。开篇续核用例按补充批准更新后单项也通过。现行 `freeze_inputs`、`report_blocks` 和 `check_comparisons` 的实现逐字等于基线。分层、编译、JS 语法及差异检查通过。
- Node 契约 57/57 项通过。390px 页面冒烟验证两阶段生成进度、跨选案例剔除、打印隐藏及工具栏无横向溢出，记录在 `.test-artifacts/quick-postwrite-replacement/browser-jZ5dVF/manifest.json`。
- Chrome 真实路由与存储的合成验证 11/11 场景通过，记录在 `.test-artifacts/quick-postwrite-replacement/platform-mwugwjuu-20388/result.json`。核验时留在阅读页，停止后按原范围继续，随后全篇补核未重查已完成原句。历史刷新仍是原版本。桌面工具栏可完整显示标题与当前/历史切换。
- 导出检查比对 Word 实际 DOCX 正文、Markdown 字节、PDF 渲染器入口 HTML 和飞书发送前内容。会话与历史两个版本入口都检查了「正文」及「正文 + 证据」。飞书发送使用替身，PDF 原生渲染未纳入本轮。
- 合成记录证实快速首次写作不调用 AI 核验，旧的 Python 校验仍执行。真实规模报告质量、实际端到端耗时和真实飞书均未验收，合入主干为 NO-GO。分支原有的标准报告前端进度问题可在处理非 Postwrite 阶段时复现，范围外保持原状。

下面的实施与验收记录来自快速模式替换的早期阶段，当时首次生成自动核验。现行行为以本节及报告模式契约为准。

## 开发状态

- 分支 `codex/feature-quick-postwrite-replacement`，基线 `c192813de4c3508e9c7207960c12aebbd67231bf`。该提交的代码树与 `c19b050` 一致。
- 修改保存在独立工作树。离线和隔离浏览器验证已完成，合入和部署验收为 **NO-GO**。真实模型质量和耗时留待定额回放。
- 核心写作、登记、核验和运行检查点保留回退后主干上的实现。通过现有问卷编排选择引擎。按所选版本冻结和读取报告正文、原始回答及核验信息。

## 功能验收

| 编号 | 当前结果 | 证据或限制 |
|---|---|---|
| F01 | 离线通过 | 新快速进入 `postwrite-v1`。旧逐题生成模块已删除。 |
| F02 | 浏览器通过 | 三种模式可见，快速说明改为整份写作及核对依据。 |
| F03 | 离线和浏览器通过 | 验证四字段提交以及进入写作的 `research_task`，含分析思路。 |
| F04 | 早期浏览器验收适用于四步流程 | 现行快速流程在数据确认后进入 Step 3 规划、修订与确认，再写作。仍无需单独统计请求。 |
| F05 | 离线通过 | 快速、观点洞察和统计分流。独立开关退出新任务。专业统计表固定为统计解读。 |
| F06 | 离线和浏览器通过 | 真实阶段沿用基线。初稿失败可重试，完整正文已保存才发出相应事件。 |
| F07 | 离线和浏览器通过 | 续核验沿用原版本的正文、检查点和模型快照，审阅结果在独立面板显示。 |
| F08 | 新链路通过 | 旧前端补题入口和逐题重试路由已退役，续核验使用 `/audit/resume`。 |
| F09 | 部分验证 | 新快速重生成新增版本，写作继续使用所选版本的冻结资料。不同产品模式和退役记录拒绝重复匹配。同模式重复文件的浏览器全流程尚待覆盖。 |
| F10 | 离线和浏览器部分覆盖 | 来源、版本、追问、导出准备有回归用例。浏览器通过原文、筛选、翻译重试和键盘关闭。Word/PDF 验证到导出准备及所选版本输入，飞书验证到发送前准备。 |
| F11 | 已定向清理 | 停止 18081 后按已批准的 ID 和完整摘要删除 2 条单版本旧快速历史。其余 53 条逐条核对内容摘要与顺序。 |
| F12 | 离线通过 | 旧生成、补题、目录及三个提示词入口已移除。共享导出、续核验日志及回放入口已接入当前契约。原模型快照只读识别退役键。 |
| F13 | 开发文档及本次离线证据已记录 | 参见下表。合入验收仍需真实规模回放。 |

## 测试场景

| 编号 | 验证结果 |
|---|---|
| T01 | 离线三模式路由对照。新快速用写作核验，另外两种模式使用原引擎。 |
| T02 | 离线确认有专业统计表时仅允许统计解读。 |
| T03 | 离线检查纯客观题写作、开放题完整输入、混合题、Other 原答、分支规则和有效回答数。 |
| T04 | 浏览器提交四项背景，验证方案重点、大纲、修订和确认。核对后端冻结的分析重点、章节与分组统计，以及浏览器没有单独统计请求。 |
| T05 | 相同合成材料对照保留的直接写作核验路径。写作数据包、模型消息和固定返回正文一致。 |
| T06 | 离线覆盖成功、初稿失败、登记失败、核验失败和用户停止。浏览器覆盖初稿失败后重试。 |
| T07 | 离线及浏览器核对继续核验保持正文及版本号。另有已完成项、次数预算、追问和用量回归。 |
| T08 | 离线覆盖冻结版本重生成、上限、互斥及跨模式重复过滤。同模式重复文件的浏览器全流程待补。 |
| T09 | 离线覆盖历史恢复、所选版本数据和用量。隔离浏览器通过多个历史版本切换、重进历史和刷新后的核验结果验证。 |
| T10 | Python 来源翻译回归与浏览器原文、玩家字段、筛选及翻译重试通过。 |
| T11 | Markdown/Word/PDF/飞书断言验证所选版本与正文/原文范围。真实飞书送件和 PDF 页级渲染不属于本轮离线证据。 |
| T12 | 旧退役键快照通过精确摘要校验，当前可选任务目录已删除退役键，未知任务键被拒绝。 |
| T13 | 旧生成模块、旧补题路由、频次界面和读取投影已清理。下载、日志和回放入口已完成增量改造。 |
| T14 | 合成数据覆盖备份一致性、只删除指定旧卡、拒绝混合版本、拒绝现行版本及源变化。停服后验证真实备份，原子保存定向删除结果，写后核对剩余记录。 |
| T15 | 390px 浏览器冒烟通过。覆盖浅/深色界面、键盘选择、四字段、错误后重试、来源和续核验。快速生成冒烟使用真实静态前端和合成 HTTP/SSE 响应。追加的 Chrome 隔离验收使用真实 HTTP/SSE、业务路由与存储，模型返回采用合成数据。 |
| T16 | 洞察和统计走原流程；受控模型网关回归检查各自原模型环节。真实模型报告质量、覆盖度和耗时留待回放。 |

## 本次验证记录

- Python 定向回归 126/126 通过，运行记录为 `.verification/quick-postwrite-replacement/run-uciex7hk/unittest.log`。
- 扩展 Python 回归 257/258 通过，运行记录为 `.verification/quick-postwrite-replacement/run-dg6sz1y9/unittest.log`。唯一错误为未修改的历史存储并发用例在 Windows 的 `os.replace` 触发 `WinError 5`。工作树及准确基线单项复验均通过，记录分别为 `run-al0g3fix/unittest.log`、`run-47j78tmr/unittest.log`。
- 另有三个重复报告回归用例在准确基线复现同样的 2 失败、1 错误（`run-k3uqui7m/unittest.log`）。它们涉及已有权限测试桩、版本可生成标志以及页面直接重生成的旧断言，待另行决定。
- 首轮 Node 契约 38/38 通过。真实静态前端的 Chrome 冒烟通过，产物在 `.test-artifacts/quick-postwrite-replacement/browser-GdBT9b/`。截图与清单一并保存。
- 后端分层检查、Python 编译、JavaScript 语法检查和 `git diff --check` 通过。

- 增量定向回归 98/98 通过，见 `.verification/quick-postwrite-replacement/run-2m2q0hq_/unittest.log`。更广的飞书组合运行有一条实际应用挂载测试被通用离线守卫阻止。该用例在独立数据目录、无外网和无真实 .env 的守卫下单独通过，见 `.verification/quick-postwrite-replacement/callback-u_9alnop/unittest.log`。
- 增量 Node 契约 46/46 通过。隔离 Chrome 真实路由端到端 10/10 通过，附录产物在 `.test-artifacts/quick-postwrite-replacement/platform-mwoo7jt5-61708/`。覆盖历史选版、实际续核验、失败重试、刷新和正文定位，并复核了存储及调用。
- 两个回放脚本命令行入口检查通过。已完成合成和隔离验证，真实模型回放仍待批准。

## 已实施的增量范围

| 路径 | 具体改动 | 验证 |
|---|---|---|
| `app/services/export_download.py` | 调用当前核验版的来源解析器，原有下载版本/所有者边界沿用。删除任务分支在 `app/services/report_history.py` 为此消费者暂留的旧命名入口。对退役报告返回明确提示。 | 选定版本和所有者隔离对照，Word、Markdown、PDF 和飞书准备回归。切错版本会让正文或原文归属错误。 |
| `app/services/report_runtime_logging.py` | 绑定名为 `resume_audit` 的续核验参数，删除旧逐题进度和补题提示，保留真实核验状态和失败记录。 | 合成续核验检查实际阶段、版本、用量及停止结果。 |
| `tests/test_report_postwrite_opening.py`、`tests/test_report_postwrite_opening_frontend.js` | 将旧洞察开关及已删资源引用才可触发的用例改为新快速入口，保留开篇写作要求、来源和旧检查点兼容断言。 | 后端及 Node 开篇回归，使用固定输入和输出。 |
| `scripts/replay_report_postwrite.py`、`scripts/accept_report_postwrite_e2e.py` | 将回放的旧开关、请求入口和内部参数改为现行产品/API 契约，沿用现有预算。 | 编译和离线入口验证。实际回放需单独批准样本、模型和预算。 |
| `scripts/verify_postwrite_player_cases_platform.py`、`tests/test_feishu_wiki_navigation_auto_update.py` | 为现有合成浏览器脚本及共享飞书夹具接入本次已批准产物根。浏览器测试启动前复查数据、工作目录、网络和归档路径。 | 在既有隔离守卫下运行真实路由的浏览器合成测试和共享飞书回归。 |
| `.env.example` | 移除已停用的独立开关和仅供旧逐题生成的示例配置。此项会影响部署样例和运行环境说明。 | 核对实际配置消费者，验证共享翻译默认值无变化。 |

增量回归核对了下载的所选版本、来源和所有者边界，以及退役报告的 409 响应。续核验日志与浏览器验证核对了原版本保存、恢复和调用记录。增量改动未新增报告模型调用，依据是沿用现有写作核验引擎、提示词、重试和预算。真实报告质量与耗时仍需实际回放。

## 数据和恢复

备份位于 `C:/Users/admin/Documents/CodexBackups/survey-web/2026-11-20-quick-replacement/`。其中 `manifest.json` 记录两个目标摘要和其他 53 条记录的完整顺序摘要，`restore-verification.json` 记录隔离恢复结果。恢复文件与批准盘点的历史 SHA-256 一致，55 条记录解析后逐项相同。2026-11-20 停止端口 18081 的 Uvicorn 监听进程及其子进程后，复核原文件、备份与恢复副本的 SHA-256 一致。仅删除两条已批准记录，写后验证其余 53 条完整摘要与顺序逐条一致。历史文件写后 SHA-256 为 `6a840ff0a8b782fab26117cdae7ae0911aed7dadf68fca86fc95c0582d08b43a`。备份和恢复副本保留，18081 当前停止。

代码回退须与历史恢复配套。恢复旧历史前应先使用可读取逐题报告的对应代码。当检查结果或工作树发生变化，应对准实际基线和历史摘要复核。

## 质量和生成速度

- 合成材料中，现行写作核验的语义输入和固定响应正文一致。新快速的正文按研究问题组织。相对旧逐题快速总结，逐题完整覆盖的契约已经改变，长尾主题、极少数体验及必要统计的覆盖风险需要人工核对真实规模样本。跨题归因、案例归属及引文可靠性也需回放检查。
- 合成纯客观题请求已实际进入写作调用。旧模式可零模型调用的此类输入，在新快速中必然新增写作工作。存在可保存初稿时，还会进入现行登记、核验流程。与旧快速整体相比，实际模型请求数、超时率、完成耗时及费用目前未知。
- 展示层保留玩家信息的快照字段放在原文证据副本中。其增加的快照体积随所选回答数量和画像列数变化。合成比对确认写作模型调用数据包没有因此增加字段。

## 工作树清单

```text
M	.env.example
M	app/core/config.py
M	app/core/llm_model_registry.py
M	app/core/runtime_logging.py
M	app/routers/survey.py
M	app/schemas/requests.py
M	app/services/export_download.py
M	app/services/history_service.py
M	app/services/llm_model_settings.py
M	app/services/report_engine.py
M	app/services/report_history.py
M	app/services/report_modes.py
M	app/services/report_partial_rerun.py
D	app/services/report_quick_mode.py
D	app/services/report_quick_outline.py
D	app/services/report_quick_pipeline.py
M	app/services/report_runtime_logging.py
M	app/services/report_versions.py
M	app/services/settings_service.py
M	app/services/survey_service.py
M	app/storage/prompts.py
A	docs/quick-postwrite-replacement.md
M	docs/report-modes-contract.md
D	docs/report_quick_mode.md
M	harness-workbench/ARCHITECTURE.md
M	scripts/accept_report_postwrite_e2e.py
D	scripts/replay_quick_report.py
M	scripts/replay_report_postwrite.py
M	scripts/verify_postwrite_player_cases_platform.py
A	scripts/verify_quick_postwrite_replacement.py
M	static/index.html
M	static/js/core/core.js
M	static/js/features/history.js
D	static/js/features/report-quick.js
A	static/js/features/report-sources.js
M	static/js/features/report.js
M	static/js/features/settings.js
M	static/js/features/survey-entry.js
M	static/js/features/survey.js
D	static/report-quick.css
A	static/report-sources.css
D	tests/fixtures/report_pipeline/quick_mode_cases.json
M	tests/settings_navigation_ui.cjs
M	tests/test_feishu_evidence_navigation.py
M	tests/test_feishu_navigation_notifications.py
M	tests/test_feishu_wiki_navigation_auto_update.py
M	tests/test_llm_model_business_acceptance.py
M	tests/test_llm_model_recovery_acceptance.py
M	tests/test_llm_model_settings.py
M	tests/test_llm_model_snapshots.py
M	tests/test_postwrite_player_cases_platform.js
M	tests/test_prompt_settings.py
A	tests/test_quick_postwrite_replacement.py
A	tests/test_quick_postwrite_replacement_frontend.js
M	tests/test_report_modes_lifecycle.py
M	tests/test_report_postwrite_flow.py
M	tests/test_report_postwrite_frontend.js
M	tests/test_report_postwrite_opening.py
M	tests/test_report_postwrite_opening_frontend.js
M	tests/test_report_postwrite_setting.py
M	tests/test_report_postwrite_setting_frontend.js
D	tests/test_report_quick_mode.py
D	tests/test_report_quick_mode_flow.py
M	tests/test_report_quick_mode_frontend.py
M	tests/test_report_quick_mode_setting.py
D	tests/test_report_quick_outline.py
D	tests/test_report_quick_pipeline.py
M	tests/test_report_rerun_style.py
M	tests/test_report_runtime_logging.py
M	tests/test_report_source_translation.py
M	tests/test_report_version_history_export.py
A	tests/test_retire_legacy_quick_data.py
M	tests/test_runtime_logging.py
M	tests/test_settings_navigation.py
```
