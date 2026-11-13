# M1 批次 3：逐条接收、固定位置额度与 S2

基线：9d80c9eef8792c2e805f5bf14cb4040ef1ce56e9。工作树：
`C:/Users/admin/.codex/worktrees/postwrite-m1/survey-web`，分支 `codex/feature-postwrite-m1`。
用户于 2026-11-13 批准本文件所列范围、合成隔离验证及每批自测通过后独立提交。
任务名称按用户最新要求固定为“报告核验 v1.3｜逐条接收、数字与身份核对”，不随开发阶段更名。

## 范围与行为

只对新冻结的 target-rules-v1.3.2 启用 per-item-v1。保留 v1.2 和 v1.3.1 的契约、
默认提示词、整批校验、计次和展示分支；不迁移或改写已有任务。

- 第一次派发前保存正文块清单、全局 Unicode 码点位置及数字定位锚点；后续 C 输入直接读取保存的块清单。
- 数字锚点本批仅检测完全漏登记，不启用 D1 分类、单位豁免或 D4 阈值。
- 通过的条目独立持久保存、准入；失败项独立保留位置、原因、候选和纠正额度。歧义只阻断相关位置（S2）。
- 键为 body_hash 命名空间中的 start、end、registration_type、block_id。条目 ID、批次 ID、运行 cycle 不进入键。
- 首次 C 响应计第 1 次，成功的纠正也计次。三次为终身总额度；换 ID、拆批、继续、独立进程重载均不恢复。第四次不派发。
- 同一 HTTP 可同时处理多个位置；每个位置引用同一 logical_id，不把位置数当实际 HTTP 数。HTTP 次数仍由原尝试台账记录。
- 已接收条目不随其他纠正重新校验或覆盖；只有明确待纠正的原位置可以补登记。平台保留原内部身份，记录 C 改名的别名；不同父批次的局部 C 编号仍可重复。
- 当前覆盖按已接收条目累计，不能被一次纠正的子集覆盖掉。
- 每条绑定自己的接收轮次和原请求/响应证明；已接收子集及证明只追加、不替换。不能用整批最后一次回执替代此前合格条目的证明，不能把原来部分失败的回执重新整批校验。
- A 补来源仍走原独立请求及台账；其披露后仅重开对应 C 位置，保留首次 C 次数，不重做其他已接收条目。不改 A 首次写作。
- 新 C 提示词使用既有 VERSIONED_POSTWRITE_PROMPTS 机制，不新增旧可编辑目录条目，不覆盖任何保存的自定义内容。
- 前端显示没有 C 条目的平台缺口，按码点定位；缺口属于未完成原因，不自动认定高风险、不修改正文。

## 批准范围对照

本批共 14 个文件。以下路径均相对于上面的完整工作树根目录。

| 文件 | 操作及范围 |
|---|---|
| app/schemas/report_audit.py | 修改：追加 v1.3.2 契约及新任务选择，旧契约不变 |
| app/core/config.py | 修改：新增 C 逐条登记默认文本；部署敏感，未部署或重启 |
| app/storage/prompts.py | 修改：独立版本化默认值，旧目录不变 |
| app/services/survey_service.py | 修改：新冻结契约选择新 C 默认值；A 首次写作不改 |
| app/services/report_audit_registration.py | 修改：固定清单、三元位置键、逐条校验、S2、只读条目保护 |
| app/services/report_audit_packing.py | 修改：仅新契约的 C 阶段指纹更新 |
| app/services/report_audit_jobs.py | 修改：逐条存取、终身额度、交付证明、累计覆盖、A 补充衔接及视图 |
| static/js/features/report.js | 修改：新协议缺口数量提示 |
| static/js/features/report-postwrite-review.js | 修改：平台缺口展示与定位，不改变旧协议显示 |
| scripts/run_report_audit_offline_tests.py | 修改：隔离验证、新测试、父提交和三处变异副本 |
| tests/test_report_audit_v13_protocol.py | 修改：批次 2 夹具固定原 v1.3.1 契约，原断言不改 |
| tests/test_report_audit_m1_b3.py | 新增：业务、持久化、独立子进程、材料证明、协调器验收 |
| tests/test_report_audit_m1_frontend.js | 新增：合成缺口展示及旧协议保护 |
| docs/report-audit-m1-b3.md | 新增：本交接与需求—测试对照 |

未改 .env、.env.example、.gitignore、依赖或存储层；未处理批次 2 回执所述 docstring 格式问题。

## 需求—测试对照

下面测试均位于 test_report_audit_m1_b3.py。父提交和三处变异必须使用同一新测试文件，
证据包含源码哈希、实际导入的 app 路径、测试日志与失败断言；导入失败不算新行为证明。

| 要求及出处 | 测试名 | 父提交实测 | 本提交实测 |
|---|---|---|---|
| §1.2、REG-ITEM-01、M1 §2/5.3 | test_REG_ITEM_01_five_rows_keep_three_and_correct_only_failed_two | 业务断言失败 | 通过：1/3/5 先保存，只纠正 2/4，旧交付证明仍有效 |
| M1 已接收项保护 | test_accepted_rewrite_even_with_new_id_does_not_overwrite_or_revalidate | 业务断言失败 | 通过：换名改写被拒，原条目逐字保留 |
| §1.2、REG-ITEM-02、A25 | test_REG_ITEM_02_missing_entire_numeric_row_keeps_key_and_quota_across_restart_and_rebatch | 业务断言失败 | 通过：无 C 条目仍有三元键；另批、第 3 次由独立解释器执行；无第 4 次，3 条实际台账 |
| 换 C ID、成功也计次 | test_changed_item_id_keeps_failed_position_attempts_and_success_attempt_is_counted | 业务断言失败 | 通过：原键第 2 次成功，不清零 |
| S2/B15、Unicode 位置 | test_S2_ambiguous_row_keeps_other_item_then_accepts_explicit_location | 业务断言失败 | 通过：合格兄弟先保存，歧义位置分别保留 |
| 首次派发前固定清单 | test_manifest_saved_before_dispatch_and_cannot_be_changed | 业务断言失败 | 通过：创建即保存，不得补改 |
| A31/A38、旧 v1.3.1 | test_original_v131_still_rejects_whole_batch_and_has_no_item_registry | 通过（回归保护） | 通过：仍整批退回、按原父目标计量 |
| 无进展停止 | test_no_progress_stops_automatic_retry_without_resetting_lifetime_budget | 业务断言失败 | 通过：停止重复无进展请求，已用终身额度保留 |
| 独立材料请求合法性 | test_bad_global_material_request_does_not_discard_independently_valid_rows | 业务断言失败 | 通过：合格条目保存，非法材料申请不应用 |
| 继续不可删除次数 | test_saved_lifetime_attempts_cannot_be_deleted_on_continue | 业务断言失败 | 通过：改写被拒，磁盘记录保留 |
| 局部 C ID 的原有作用域 | test_local_C_ids_may_repeat_in_independent_parents_without_overwriting | 通过（回归保护） | 通过：两批 C1 是两条，不互相替换 |
| 总规则：默认值与自定义隔离 | test_new_C_default_is_versioned_and_does_not_replace_custom_or_legacy_catalog | 业务断言失败 | 通过：新默认可选，原目录和自定义不变 |
| 独立交付、C/A 衔接、换 ID | test_independent_delivery_proof_keeps_A_disclosure_and_only_reopens_its_C_item | 业务断言失败 | 通过：A 后仅原条重开；改名不生重复条目，C 第 2 次保存原来源性质 |
| 同段部分失败的累计覆盖 | test_same_block_coverage_keeps_accepted_siblings_across_correction_subsets | 业务断言失败 | 通过：第一次 C1、第二次 C2，当前覆盖保留两者 |
| A25、实际协调器与完成后不重跑 | test_coordinator_completes_partial_C_and_B_without_repeating_finished_work | 业务断言失败 | 通过：C 两次、B 完整结束，HTTP 台账一致，再运行不新增请求 |

Node 测试分别覆盖：完全漏登记无 C 条目也展示；缺口不成为高风险或核验完成；旧协议忽略新字段；解决缺口后移除标记。
真实浏览器 8 项检查覆盖实际审阅 DOM、实际 report 横幅、emoji 后码点定位、正文不变、旧协议与解决缺口。
浏览器使用合成纯文本 lexer，不代替真实长 Markdown 验收。DOM 证据独立保存并校对最终前端源码指纹。

## 验证命令与证据

```text
python -B scripts/run_report_audit_offline_tests.py --suite related --checks --frontend --m1-b3-evidence
```

所有运行位于 `.verification/postwrite-target-offline/validation/<run>/`，DATA_DIR、TMP/TEMP、
独立解释器与变异副本均隔离。runner 在首次 app 导入前安装保护；不启动应用，不读取真实 data/。
父提交源码来自 git archive 9d80c9e，只提取受版本控制的 Python/JS 文件，不复制 .env、data/、.git 或验证档案。
三个变异分别移除键中的块 ID、重载 cycle 后清零额度、一条失败即丢弃全部合格条目。
变异只在副本发生；生产源文件不改坏、不借助模型或真实数据。

最终完整运行：`.verification/postwrite-target-offline/validation/89e04fd9/summary.json`。
Python **746/746**（本批新测试 15 项），Node **130/130**，分层、编译和证据完整性检查全部通过，耗时 132.709 秒。
父提交同一测试文件实测 **13 项业务断言失败、2 项旧行为回归通过**，逐条见同目录 `requirements-results.json`。
三处变异分别抓到 1、1、7 项失败，见 `m1-b3-cases/*/result.json` 与各自 mutation/source-manifest。
真实 HTTP 0、真实 data/ 读取 0、新模型 tokens 0；故意触发的网络/数据负控制单列，均已拦截。
独立子进程的重载调用与全部阶段台账均在隔离目录。

浏览器 8/8：`7b5e41f2/m1-b3-browser/browser-result.json`；静态服务已停止。
最终源码与该 DOM 页的两份实际前端代码指纹一致，读回记录为 `89e04fd9/browser-evidence-readback.json`。
提交后准确提交号、14 个文件的 Git blob 哈希和工作树哈希另存同目录 `commit-readback.json`，不把提交号写入自身提交。
旧协议字节对照使用真实父提交 9d80c9e 的六份源码；原有断言没有删除或放宽。
此前定位运行保留原日志：部分测试或工具失败的记录不删除，也不冒充最终通过证据。

## 影响、未验证项和检查点

报告质量：合成测试可证明位置、来源交付、合格条目保持及版本隔离；不能证明真实 C/B 能稳定填对，
也不能证明报告准确性、信息完整性、主题覆盖或引用可靠性已通过真实模型验收。
数字锚点识别、位置归属和全新逐条协议可能增加缺口；保持正文原样、明确未完成，不掩盖这些风险。

报告速度：新任务必然增加清单、哈希、逐条检查及持久化开销。部分失败时请求只覆盖失败项，
但材料、提示词和缺口规模仍可能增加输入、纠正次数或超时；净总耗时尚无真实测量。
测试耗时不是生产报告生成速度。M1 真实模型调用、实际新 tokens、真实数据读取均须为 0。

整体 NO-GO。生产关停宽限、中途取消恢复安全性、断电持久性、长正文 DOM 等既有未验证项继续保留。
本批提交后停在检查点 A，交 Claude 复验；Claude 通过且用户同意，且真实小样本已有结果后，才开批次 4。
不实施 D1–D3 后三批或批次 7 以后内容，不合入、不推送、不部署、不操作真实 data/。
