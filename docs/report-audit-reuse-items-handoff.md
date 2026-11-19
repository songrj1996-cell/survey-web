# 短引用纠正与逐条接收修复交接

日期：2026-11-19。用户批准六文件及隔离离线验证，随后取消 Claude 复验，改由 Codex 完成自检。本记录的修复验证阶段为零真实模型调用；后续单独批准的小样本冒烟另见 `docs/report-audit-smoke-plan.md`。用户现已批准将六文件修复与三文件冒烟工具分成两个独立提交，并在新工作树整合 main 后做零调用验证；不最终合入 main、不推送或部署、不操作真实 data/。

## 交付状态和边界

- 类型：BUG，短引用纠正与逐条接收不兼容。
- 分支：`codex/bugfix-audit-reuse-items`。
- 工作树：`C:\Users\admin\.codex\worktrees\postwrite-reuse-fix\survey-web`。
- 修复父基线：`8781b9293871122ce28d019eadd8115f34c3009f`。独立提交号以 Git 日志及整合交接为准，不将提交号写回自身。
- 主工作树 `C:\Users\admin\Desktop\survey-web` 保持干净，HEAD 为 `c19b050ac1303d02608f75bc65e1d41f1a9e94d4`。
- 原工作树 `C:\Users\admin\.codex\worktrees\postwrite-m2-review\survey-web` 的 Luna/Sonnet 冒烟证据和三份未提交工具均保留。工具后续经批准复制到本工作树，按单独提交交付，不覆盖原证据。
- 已完成修复和离线验证；后续小样本真实经过短引用还原及新增数组校验，第三条案例仍因数量关联缺失而未接受。用户已知情接受将该非高风险登记缺口延期，不再作为必须补修项。小节仍是 partial，不能改写为全通过，也没有全篇质量验收结论；现进入授权的工程整合验证，不重复真实调用。

## 六个文件和修复机制

| 文件 | 改动 |
| --- | --- |
| `app/services/report_audit_registration.py` | 提取共享模板校验和单条展开；逐条接收先还原完整草稿及位置，再执行原有完整校验。坏引用按条拒收，独立合格完整条目继续接收；保留完整失败草稿用于下一轮及重启。分类数组可替换字段按冻结协议版本开放；保留哈希、正文、材料、父项、职责协议、固定条目和状态保护。 |
| `app/services/report_audit_jobs.py` | 向逐条校验传递本轮真实草稿和短引用模板；不改变调用额度、自动重试、任务调度或 B 判断规则。 |
| `app/services/report_audit_packing.py` | 逐条协议的短引用说明明确“已接收条目不重报”，列出本版本可替换字段，无法沿用时要求完整条目；旧整批协议仍使用原说明。 |
| `tests/test_report_audit_v13_reuse_items.py` | 新增 13 项针对性测试，以及原 Sonnet C3 回包的零调用离线重放函数。 |
| `scripts/run_report_audit_offline_tests.py` | 注册测试、真实父版本对照和三项变异检查、保存回包重放；子进程仅允许固定入口、固定参数及指定隔离源目录的精确环境。 |
| `docs/report-audit-reuse-items-handoff.md` | 本交接及验证边界。 |

本轮未修改报告写作提示词、正文生成与结论产出逻辑、模型配置、数据结构的历史迁移或业务门槛。“都”的判定及显式数量关联规则沿用原实现。线上旧任务及保存记录未重写。既有测试文件和测试断言未修改。

分类数组开放范围：v1.3.3 为 numeric/quantifier，v1.3.4 加 identity，v1.3.5 及之后再加 ranking。v1.2、v1.3.1、v1.3.2 不因此开放新字段。数组按字段整体替换，未经完整校验不得接收；不补默认字段，不把未接受草稿当作有效结果。

## 验证结果

路径以下均相对于本工作树；所有证据保留于已批准的 `.verification/postwrite-target-offline/validation/`。独立 DATA_DIR 在每次验证目录的 `sandbox/data/`，导入配置前设置，禁用 dotenv 和真实 HTTPX 传输；未启动应用服务、未导入 app.main。

### 1. 修复、父版本、变异和原回包

命令：

```powershell
python -B scripts/run_report_audit_offline_tests.py --suite reuse-items --reuse-items-evidence --reuse-items-replay C:/Users/admin/.codex/worktrees/postwrite-m2-review/survey-web/.verification/report-audit-smoke/live-20261119-sonnet-01 --checks
```

证据：`.verification/postwrite-target-offline/validation/0ca6c4ea/summary.json`、`tests.log`、`reuse-items-cases/*/result.json`、`source-manifest.json`、`mutation.json`。

- 主套件 **46/46 通过**，含新增 13 项；0 failure、0 error。
- 精确父版本 `8781b929...` 与当前实现运行同一份测试（SHA 一致），并核对实际导入的三个后端模块路径。父版本运行 13 项，出现 21 个断言失败（含子用例），0 error；当前实现 13/13 通过。
- 三项变异分别撤掉“逐条校验前展开”“按版本开放分类数组”“已接收条目保护”。断言失败数分别为 **6、16、2**，均无导入、语法或运行错误；测试确能检测这些保护缺失。
- 版本、冻结、哈希等原有保护是对照项，不要求父版本失败。13 项中 10 项方法捕捉新修复行为，另外 3 项方法验证原有不变量。
- v1.2 / v1.3.1 固定夹具真实请求消息的 SHA 在父版本、当前实现及三个变异副本中完全一致：`ad366ce741ea24bbb3490f8d24a001e0e7fed7fc58389b02a9c237561c31e9a9` / `4ddc7ae3a1ab5bb50b33914753884295097bf8c950733c0a177c87a7e3fb2179`。这是固定夹具的兼容证据，不代表穷举所有旧输入。
- 同一批短引用只计算一次共享模板哈希；完整条目与等价短引用的逐条验证结果一致。
- 工作负载真实 HTTP 传输尝试 0、真实 data 读取尝试 0、意外保护器拦截 0；5 类负向控制全部存在并被正确拦截。其中 2 次 HTTPX 拦截是故意构造的负向控制，没有请求送出。
- 边界检查、app 及改动 Python 文件编译、验证期间源文件不变、保护证据完整性全部通过；耗时 49.913 秒为离线测试耗时，不是报告生成速度。

### 2. 大范围回归

命令：`python -B scripts/run_report_audit_offline_tests.py --suite related --checks`。

证据：`.verification/postwrite-target-offline/validation/7921ffc9/summary.json`、`tests.log`。

**1035/1035 通过**。覆盖 M1/M2/N3、登记/打包/核验任务、历史版本与导出、写作流程、用量、编号、提示词设置及协议等既有测试。边界、编译、源文件不变和保护证据检查通过；工作负载真实 HTTP、真实 data 读取尝试、意外拦截均为 0。耗时 180.138 秒。

已有前端夹具由套件生成但本轮没有操作真实 DOM，也没有运行 Node 前端套件；本轮未修改前端文件或交互。

### 3. 针对性测试清单

模块：`tests.test_report_audit_v13_reuse_items`。下列 13 项当前实现全部通过。

| 类 | 测试名 | 保护的行为 |
| --- | --- | --- |
| ReuseContractTests | test_four_v136_classification_arrays_can_be_explicitly_replaced | 四类分类数组允许显式完整替换 |
| ReuseContractTests | test_full_and_short_rows_have_identical_per_item_results_and_one_template_check | 完整条目/短引用等价，共享哈希只校验一次 |
| ReuseContractTests | test_frozen_item_cannot_be_replaced_even_by_a_valid_complete_row | 合法完整条目也不能覆盖已接收项（原有保护对照） |
| ReuseContractTests | test_patch_array_availability_follows_each_frozen_contract | 逐版本开放新增字段 |
| ReuseContractTests | test_new_arrays_are_not_opened_in_legacy_or_unpublished_rule_versions | 旧版本不开放新增字段（原有保护对照） |
| ReuseContractTests | test_hash_body_packet_owner_and_contract_binding_remain_required | 模板、正文、材料、父项、职责、状态、编号和基线绑定（原有保护对照） |
| ReuseContractTests | test_item_notice_excludes_accepted_rows_and_lists_versioned_patch_fields | 新说明不要求重报已接收项，旧说明保持原样 |
| ReuseCoordinatorTests | test_pending_short_reference_is_expanded_before_sibling_overlap_check | 待纠正引用先还原精确位置，再做同块保护 |
| ReuseCoordinatorTests | test_bad_short_hash_does_not_discard_a_good_full_sibling | 错哈希仅拒收坏引用，保留独立合格完整项 |
| ReuseCoordinatorTests | test_invalid_reuse_changes_are_local_and_frozen_rows_stay_protected | 已接收项不可改，坏引用不连坐有效纠正项 |
| ReuseCoordinatorTests | test_changed_classification_is_revalidated_and_retry_baseline_stays_full | 错误分类仍拒收，完整失败草稿持久化，重启不恢复额度 |
| ReuseCoordinatorTests | test_new_classification_arrays_pass_through_full_native_validation | 分类数组经真实协调器和原完整校验接收 |
| ReuseCoordinatorTests | test_completed_B_result_and_real_delivery_proof_are_not_repeated | 旧 B 结果、快照和实际材料送达凭据不变，不重跑 |

### 4. 保存的 Sonnet C3 原回包重放及未解决项

证据：`.verification/postwrite-target-offline/validation/0ca6c4ea/saved-sonnet-replay/result.json`。读取原始 request.json/response.txt、frozen.json 和 final-job.json，正文、模板、材料及已接受项均沿用保存值。回包原样验证，无人工修正、无新调用、无覆盖旧运行结果；四份输入哈希前后相同，已接收项不变。

- C3 短引用成功展开到正文 **[114,166)**；四类分类字段可以进入正常严格校验，不再误报覆盖 C1/C2。
- 回包重报的 C1/C2 仍按只读项拒收，不改变原结果。
- **C3 仍未接受，新增接受项 0。** 原回包的 quantifier_mentions 在“都”上填写了 `category_label=R011与R015两名点名玩家`、`population_id=named_R011_R015`，但所绑定数量登记没有一致的这两个身份字段，原有规则报“数量绑定的类别或群体不一致，数值相同不能代替显式关联”。表现为 C3 条目、“都”、R011、R015 四个待纠正位置；这是同一数量绑定问题在四个位置的反馈，不是四次新调用。
- 本轮不放宽“都”的门槛，不由程序替模型补填类别、群体或材料，不扩大已批准 bug 范围。新说明要求不在可替换字段列表时返回完整条目；`category_label`/`population_id` 不在本次新增数组字段白名单中。
- 这证明修复后不再被传输格式挡住，同时仍能拒绝登记不一致；**不证明 Sonnet 已通过完整冒烟，更不代表真实报告质量验收通过。** 原 Luna 运行也未重跑或改写。

## 质量、速度和限制

**报告质量：** 本轮暂未发现对报告正文准确性、完整性、主题覆盖或引用可靠性的直接负面影响：写作和正文生成文件未变，回归中的写作/历史/用量等保护通过。核验端风险是短引用错误绑定可能使条目错位或绕过校验；模板绑定、先定位、原完整校验、只读保护、持久草稿、混合回包及三项变异已覆盖。所有规则仍严格执行，可能继续留下待纠正缺口，如本次原 C3 回包。真实模型是否稳定遵循新说明及报告级遗漏率证据不足，不能用离线通过保证真实质量。

**报告生成速度：** 正文写作链路没有新增处理；含短引用的纠正批次必然增加本地模板校验、还原及版本字段检查，共享模板每批只校验一次已有断言证明。逐条 C 纠正说明有变化，其 token 和真实延迟变化未测；模型因说明改变而产生的纠正成功率、超时及总耗时证据不足。原先被格式误挡、现在合格的条目会进入正常 B 核验，因此相对提前失败的运行可能增加后续核验耗时与费用，这属于恢复原定工作，并未提高请求额度或增加自动重试。不能以离线测试秒数替代真实速度测量。

**共享风险与回退：** 三个后端文件由其他报告核验任务共用；未来同步前需重新核对冲突和冻结协议。改动未提交、未启用或部署，当前运行环境不受本工作树自动影响。若后续批准交付，可按这三个后端文件及验证文件形成独立修复提交，出现回归时回退该提交；不得覆盖其他任务或真实记录。当前没有任何合并、提交或回滚写操作授权。

## 过程记录和待清理文件

早期验证保留了入口白名单未登记、父版本副本漏带根目录 Python 依赖等失败记录；这些是本次新验证工具的准备问题，随后已修正，最终父版本及变异均无运行错误。旧失败记录不充当通过证据，未清理历史证据。

验证过程中误建了未批准路径 `C:\Users\admin\.codex\worktrees\postwrite-reuse-fix\survey-web\.verification-reuse-console.txt`，实际为 0 字节空文件，不含输入或日志。2026-11-19 用户批准后，核实精确路径及大小并仅删除该文件；文件不存在检查和 git status 已确认清理完成。清理不影响报告质量或生成速度，六文件交付范围不变。
