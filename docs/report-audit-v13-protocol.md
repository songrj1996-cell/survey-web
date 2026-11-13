# 批次2：v1.3协议骨架与版本隔离

日期：2026-11-13。修改与离线验收完成，待批准独立提交。整体 **NO-GO**，真实模型质量与速度未经验证。

基线：`fa7d57d411780f38ca636414665e8c20177e2cd1`。
分支：`codex/feature-postwrite-v13-protocol`。
工作树：`C:\Users\admin\.codex\worktrees\postwrite-v13-protocol\survey-web`。

授权依据：用户批准本批16文件、新工作树、隔离Python/Node测试，以及仅绑定127.0.0.1、仅服务本批合成验收目录的临时静态服务。commit另行申请；不包含合入、推送、部署、真实模型调用或真实数据操作。

## 1. 本批行为

- 只有全新、启用目标模式且没有既有基准版本的报告，在冻结时选择 `postwrite-target-v1.3`，接通已复验的玩家标签和版本化writer提示词。
- 已有版本复用自身冻结输入。v1.2不补写新字段、不升级、不重算已完成结果；明确恢复操作仍可以按原行为更新执行租约、修订和状态等运行元数据。
- `TARGET_PROTOCOL` 保留旧值v1.2，防止原公共默认值及旧调用被整体替换；新入口显式选择 `TARGET_PROTOCOL_V13`。支持集合只含这两版，未知版本拒绝执行。
- 正文先保存、立即可读，再挂载后台任务；协议贯通登记、B任务、本地计算、恢复、历史版本、用量和前端展示。
- 新协议字段、词表和阈值仅做数据定义与版本冻结。C本批不必返回 `numeric_mentions`、`quantifier_mentions`、`ranking_mentions`、`identity_mentions`，没有新增分类轮次或强制门禁。

目标模式开关的代码默认值仍为关闭，`config.py`未修改。本批未部署、未修改真实配置，故不能声称真实生产任务已切换。未来部署且开启目标模式时，全新任务才会走新入口；老版本仍沿用原协议。

## 2. 改动文件（精确16个）

| 文件（相对本工作树） | 内容 |
|---|---|
| `app/schemas/report_audit.py` | 新协议及支持集合；可选登记字段类型；版本化词表、量词形式、范围阈值与同义表定义。 |
| `app/services/report_postwrite_inputs.py` | 冻结完整规则数据与摘要；解析任务协议、校验支持版本及已发布规则契约。 |
| `app/services/survey_service.py` | 新建入口选择协议，writer运行记录及待挂载回执记录该协议；既有基准不重新冻结。 |
| `app/services/report_audit_registration.py` | C请求标识协议/规则摘要；沿用模板哈希隔离，新增字段不强制。 |
| `app/services/report_audit_packing.py` | 阶段契约、固定快照、B请求及复用计算分协议；新路径接通R编号整数比较；混协议拒绝混批。 |
| `app/services/report_audit_jobs.py` | 创建、派发、阶段兼容、恢复、状态输出及材料交付证据沿用各自协议。 |
| `app/services/report_audit_results.py` | 本地计算输入快照记录实际规则协议及新规则摘要；算法不变。 |
| `app/services/report_versions.py` | 更新必须匹配原版本协议、正文及任务，防止跨协议挂载。 |
| `app/services/report_history.py` | 两版历史保护、权威版本读取和保存后待挂载恢复。 |
| `app/services/llm_usage.py` | 两版后台任务均可投影到个人用量，原幂等及未知用量口径不变。 |
| `static/js/features/report.js` | 两版事件跟踪、挂载、状态和展示；跨协议事件不能更新当前版本。 |
| `static/js/features/report-postwrite-review.js` | v1.3进入既有目标核验展示路径；不改布局与原定位算法。 |
| `scripts/run_report_audit_offline_tests.py` | 新套件、源码摘要、固定Git基线只读提取及合成浏览器页面生成。 |
| `tests/test_report_audit_v13_protocol.py`（新增） | 协议与真实生命周期合成对抗测试。 |
| `tests/test_report_audit_v13_protocol_frontend.js`（新增） | 展示基线对照、协议一致性、挂载和事件隔离。 |
| `docs/report-audit-v13-protocol.md`（新增） | 本交接说明。 |

既有测试文件及断言均未修改；未新增依赖；未修改config.py、.env、prompts.py或存储层实现。未修复方案外问题。

## 3. 冻结和兼容口径

新快照外围新增 `target_protocol_contract` 与 `target_protocol_contract_hash`，完整保存 `target-rules-v1.3.1` 的数据。原 `postwrite_packet`、`packet_fingerprint`、玩家原答与物理行身份不变。writer请求仍只投影原包、标签表及instruction，不把规则词表放进写作材料。

规则契约包含：`registration-fields-v1.3.1`、`respondent-units-v1.3.1`、`ranking-mentions-v1.3.1`、`quantifier-mentions-v1.3.1`、`range-thresholds-v1.3.1`。裸词“玩家/受访者”、“最”及其排除表均保持方案内容；量词包含“超过一半”与中文/数字X成的形式定义。范围表保存五词、所有/大多数同义项及全部的单人粗区间保护约定，**不执行这些新规则**。

job保存 `protocol` 与规则契约的 `{version, fingerprint}` 描述。C请求、B快照和本地计算快照分别携带自己的协议/描述；新任务ID、快照哈希及阶段契约因此有意区别v1.2。两版不能混批、交叉挂载或借用对方的C沿用模板。

恢复按保存的契约版本查询已发布定义，不按当前默认选择器替换旧快照。更改同版本表内容、摘要、部分字段或不支持版本会阻断；缺规则契约的早期“仅预置标签”写作快照不会被自动升级为完整任务。旧版writer读取兼容仍保留。

旧辅助函数此前可以省略隐含的v1.2上下文，本批保留这一默认；持久job的 `_guard` 仍要求明确、受支持且与冻结来源及子任务一致的协议。这个兼容默认不能让一个缺协议的持久任务执行。

后续批次若修改C/B格式或算法，必须继续按协议分别维护阶段契约；不得直接改旧版全局格式造成历史任务重算。

## 4. 验证方法

命令（本工作树）：

```powershell
python -B scripts/run_report_audit_offline_tests.py --suite related --checks --frontend
```

定向迭代使用 `--suite protocol-v13 --checks --frontend`。运行器在导入任何应用模块前，只读提取固定 `fa7d57d` 的6份源码，之后在隔离守卫内执行测试并保留源码及SHA-256。Git提取不触发应用初始化，不扩展测试内的subprocess白名单。基线冻结输入、登记请求、阶段契约、任务快照、B请求、本地计算输入哈希及旧前端模型均有实际对照，不只核对常量。

合成历史及JobStore使用隔离路径，真实历史归属/绑定/发布函数参与验收；没有以补丁伪造这些被测结论。补丁用于测试配置、文件路径、collector和必要边界观察；不启动应用。

### 新增Python测试名

位于 `tests.test_report_audit_v13_protocol`：

| 类 | 方法 |
|---|---|
| `ProtocolContracts` | `test_legacy_bytes_hashes_and_stage_contracts_match_retained_fa7d57d` |
| 同上 | `test_rule_definitions_are_frozen_metadata_and_future_selector_does_not_reinterpret_saved_contract` |
| 同上 | `test_unknown_partial_or_changed_protocol_contract_fails_closed_without_upgrading_legacy` |
| 同上 | `test_registration_new_fields_are_not_required_and_reuse_templates_cannot_cross_protocols` |
| 同上 | `test_packing_protocol_hashes_integer_actor_comparison_and_mixed_batch_rejection` |
| 同上 | `test_local_quantity_and_metadata_inputs_record_their_actual_protocol` |
| `ProtocolLifecycle` | `test_actual_mixed_jobs_publish_and_recover_without_mutating_saved_tasks_or_recalling_completed_work` |
| 同上 | `test_actual_resume_keeps_completed_results_and_unknown_spend` |
| 同上 | `test_existing_scope_execution_and_aggregation_use_v13_contract_without_enabling_new_thresholds` |
| 同上 | `test_resume_dispatches_only_the_missing_B_item_and_preserves_completed_receipt` |
| 同上 | `test_new_entry_uses_labels_but_saved_legacy_base_keeps_original_protocol` |
| 同上 | `test_pending_saved_bodies_of_both_protocols_attach_without_rewriting_writer_runs` |
| 同上 | `test_binding_guards_reject_cross_protocol_downgrade_and_stale_history_cannot_erase_newer_audit` |
| 同上 | `test_usage_projection_is_idempotent_for_both_protocols_and_preserves_unknown_usage` |

新增Node测试：旧v1.2模型与Git基线逐字比较；v1.3的问题与位置保持；两版分别测试正确挂载/错误协议、正文、版本拒绝，以及跨协议/过期事件忽略；未知协议不建立观察连接。共7项。

### 结果与证据

最终回归目录：`.verification/postwrite-target-offline/validation/b85e0c26/`。**Python 731/731，Node 126/126，失败0、错误0、跳过0**。新Python测试14项、新Node测试7项，原717项Python与119项Node均保留。分层、app及相关Python编译、Node语法、源码稳定、隔离证据完整性全部通过。

| Python模块（`tests.`前缀） | 通过数 |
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
| `test_report_postwrite_player_labels` | 13 |
| `test_prompt_settings` | 21 |
| `test_report_postwrite_audit` | 38 |
| `test_report_audit_v13_protocol`（本批新增） | 14 |

`summary.json`记录逐模块计数、38个源文件摘要和隔离检查；`tests.log`、`frontend-0.log`记录逐项结果；`protocol-v13/baseline/manifest.json`绑定Git基线与源码哈希。`protocol-v13/final-handoff.json`核对批准的16文件、当前源码与通过验证版本、基线及浏览器证据的对应关系。

正常Python验收真实HTTP传输尝试0、真实data读取尝试0、新真实模型调用/token 0、非预期阻断0。5个故意负控中的HTTP2次及数据访问3次均提前阻断，另计，不混作工作负载。Windows Python audit hooks/HTTPX守卫不是操作系统沙箱。

中间失败证据均保留：`02da3b37`发现新样本缺归属字段和提前拒绝时的错误措辞兼容；`2b4bed87`发现新测试把租约等执行元数据误当作冻结工作；`89598372`定向验收通过；`2d70e70b`完整回归发现两个旧辅助路径隐含协议的兼容遗漏，已在批准文件内恢复原默认。没有为通过验收修改既有断言。

`08813c6d`完整731/126回归也通过；之后仅消除新协议保存进度时的重复整包校验，并增加缺完整规则契约的对抗输入，最终上述回归再次全部通过。

浏览器验收只服务合成HTML及本批脚本，不启动后端、不请求API或外部CDN。页面使用实际PostwriteReview及实际挂载函数，在真实Document上检查两版挂载、跨协议拒绝、面板渲染和正文不变：观察到 **PASS 8**，正文仍为合成的R002原文。证据位于 `08813c6d/protocol-v13/browser-results.json`（完整前缀同上），其两份前端源码哈希与最终回归完全一致，复用该浏览器验收而不重复运行。

静态服务仅监听127.0.0.1:8768、仅服务上述合成目录，已停止并核实端口无监听。本机GET `/index.html`为200，浏览器附带的favicon读取为404；这两次本机静态读取单列，不属于模型请求。浏览器验收不是完整业务页面、真实模型或全部Markdown定位格式验收。

全部本地验收产物被忽略，不混入提交；文档和测试入口可供复现。旧v1.2专用验收脚本未改，其结果不能冒充v1.3真实模型验收。

## 5. 影响、限制与后续

| 项目 | 验证后的判断 |
|---|---|
| 旧任务准确性/引用可靠性 | 731/126回归与基线对照中，暂未发现固定输入、快照、完成结果、展示模型或用量被新协议替换。不宣称覆盖全部历史真实任务。 |
| 新写作完整性、覆盖、自然度 | 本批接通此前已复验的标签提示词，但没有真实模型验证；稳定性改善证据不足，无法判断。模型仍看到ref/source_row/player，Q题号混淆风险继续留意。 |
| 本地保存与校验 | 新协议必然增加规则数据保存、摘要及一致性检查开销；已复用检查结果，避免每次进度保存再多做一次整包哈希/复制。不把有限合成运行时长外推到生产。旧路径不补写新规则数据。 |
| 模型输入与总耗时 | 标签输入沿用上批测算：三份大夹具token代理约+0.45%–0.74%，小夹具+9.58%。本批C/B还增加协议描述输入；未新增独立模型阶段或自动重写，但实际等待、容量边界及超时风险未实测。 |
| 协议不匹配 | 特定条件下阻断派发或挂载，保留已存正文/结果；防止把不匹配材料静默拼接，不代表被阻断任务语义有误。 |

本批另做纯数据序列化测量，见 `b85e0c26/protocol-v13/metadata-footprint.json`：规则元数据独立JSON对象为1405字符、1725 UTF-8字节；请求描述独立对象为140字符/字节（35个`ceil(bytes/4)`代理token）。前者保存在冻结快照，不投影到writer输入；后者进入C请求及B各任务，总量随任务数增长。这是对象大小，不是完整请求增量、模型tokenizer或计费记录。

本批不实现批次3逐条接收、S2、D1数字/单位豁免、D2身份前移、D3主次门禁、D4新范围阈值、D5重命名/修订或D8暂停功能。新字段缺省仍可登记；原有核验算法继续原行为，不宣称完整v1.3设计已生效，更不宣称“R编号+玩家”单位误命中已解决。

F1–F6未验证项继续保留：生产关停宽限、恢复扫描中途取消安全性、真实POSIX/断电持久性、长正文DOM性能。本批未扩大修复。

尚未提交，验证完成后另行申请一个独立commit。Claude复验并经用户同意后才能申请下一批；不合入、不推送、不部署。未来合入前须刷新main及共享文件差异，本批没有同步main。回退应通过另行授权的提交回退完成，不迁移或重算真实数据。
