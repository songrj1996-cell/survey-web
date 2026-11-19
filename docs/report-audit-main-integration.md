# 报告核验与 main 隔离整合交接

2026-11-19。用户批准两个独立提交及隔离整合验证；本阶段零真实模型调用，不最终合入 main、不推送、不部署、不操作真实 data/。

## 基线与提交

- 短引用修复六文件：`4ed56c2b36e4afbb3d86058d2d329ebdf67776dd`。
- 冒烟工具、守卫及说明三文件：`44e7369fe35cbcadbd83179c721a84df3e3a5639`。
- 原任务分支 `codex/bugfix-audit-reuse-items` 已提交且干净；样本、密钥、忽略证据均未提交。
- 待整合主干：`c19b050ac1303d02608f75bc65e1d41f1a9e94d4`。本地主干包含只读查询到的远端 `8e62e74bb53e34a80b9240c392102e0684f4fca7`。
- 整合分支 `codex/bugfix-report-audit-main-integration`，工作树 `C:\Users\admin\.codex\worktrees\postwrite-main-integration\survey-web`。
- 在新工作树将固定 main 提交合入任务分支；main 自身不移动。初始 29 个历史任务提交加上述两个提交全部保留，不重写历史。

## 冲突与范围

实际只有 `app/main.py` 的 lifespan 一处文本冲突。保留导航、群组、模型目录同步及核验后台四个上下文；按该顺序进入，逆序退出。模型目录同步和核验服务的实现、权限、开关及各自的取消/恢复逻辑不作额外修改。

其余六个双方共同改动文件 `.env.example`、`app/core/config.py`、`app/routers/settings_api.py`、`static/index.html`、`static/js/features/report.js`、`static/style.css` 自动合并并逐项复查：配置同时含核验/关停和模型目录同步项；设置路由保留暂停与目录同步/显示价格；脚本引用保留报告和模型设置双方更新；报告脚本及 CSS 同时保留核验与灰框案例功能，浏览器回归覆盖其共存。main 的模型目录、批量奖励、灰框案例等独立功能，以及更新后的 RULES、部署脚本和文档均保留。

新增 `tests/test_report_audit_main_integration.py`：提取实际 app_lifespan 的 AST 并用合成上下文执行，检查双后台均进入一次、正常退出逆序清理、部分启动失败及应用取消/异常退出。没有导入 app.main、启动真实服务或触发真实数据清理；这不证明实际 recover_pending_target_audits 中途取消的安全性。

## 已接受限制

用户已知情接受量词与数量关联缺口延期。先前真实小样本为 partial，短引用实际展开到严格校验，但第三条案例未被接受；页面保留未完成提示，不能宣传为核验全通过。不继续付费重跑、不恢复五份报告门槛。N4/N5、M2 的 U01–U08 既有未验证项沿用原记录，不借整合扩大修复。

整个历史范围含已批准 R006 编号预置及对应写作提示调整，不能说全部提交都只涉及核验；本轮整合本身不新增报告结论、写作策略或模型配置变更。默认目标核验及范围开关关闭，真实环境的既有设置未读取、未改写，不自动启用功能。

## 隔离验证与结果

所有 Python 导入先设置隔离 DATA_DIR、禁用 dotenv，HTTPX 真实传输及真实 data 路径由既有保护器拦截。核验回归产物放本工作树 `.verification/postwrite-target-offline/validation/`；主干组合后端及浏览器合成验收使用已批准 `.test-artifacts/`，不导入 app.main 或启动真实应用。模型目录测试只接受 `.test-artifacts`/`.test-tmp` 数据目录且有固定性能产物路径，因此新入口将其测试 ROOT 与 DATA_DIR 定位到同一隔离运行目录；业务代码及原测试断言不变。Windows spawn 子进程在配置导入前装入同一保护器。

| 验证 | 实际结果与证据 |
| --- | --- |
| 核验完整回归 | `python -B scripts/run_report_audit_offline_tests.py --suite related --checks --frontend`：**1035/1035 Python、155/155 Node**，边界、app 及改动源码编译、证据完整性及验证期间源码不变全部通过；证据 `.verification/postwrite-target-offline/validation/3ed3906f/summary.json`、`tests.log`、`frontend-0.log`，耗时 140.773 秒 |
| 主干及启动组合后端 | `python -B tests/test_report_audit_main_integration.py`：**107/107**，含新启动 3、模型目录 34、模型设置 22、模型路由 3、奖励批次 45；证据 `.test-artifacts/report-audit-main-integration/1708cf85/integration-backend-summary.json`、`integration-backend.log`，3 个受保护进程，耗时 10.763 秒 |
| 启动保护变异 | 同一份 3 项测试对实际组合通过；仅移除目录同步上下文产生 5 个断言失败，移除核验上下文产生 4 个断言失败（含子用例），均 0 error；证据 `.test-artifacts/report-audit-main-integration/9519aadf/lifespan-mutations.json`、`lifespan-mutations.log` |
| 模型目录浏览器 | 既有 `tests/model_catalog_sync_ui.cjs` 通过 7 组界面/实际隔离路由检查，pageErrors=[]、externalRequests=[] |
| 模型设置浏览器 | 既有 `tests/model_settings_ui.cjs` 通过 9 组发布/冲突/恢复/权限/响应式检查，pageErrors=[]、externalRequests=[] |
| 报告案例灰框浏览器 | `node --test tests/test_postwrite_player_cases_frontend.js` **38/38**，保留精确正文、版本隔离、核验定位、引文边界及浅深色/窄屏样式；合成截图与测量在 `.test-artifacts/player-case-quote/` |
| 批量奖励界面 | `node tests/other_rewards_bulk_ui.cjs` 两组检查通过，包含按录制分组选择、局部/全部已消耗、同名独立录制及原批量录入保护 |
| Git 和范围 | 无未解决冲突或 diff 空白错误；现有样本、密钥、忽略证据及真实 data/ 均未进入暂存；原修复工作树干净，main 未移动 |

两个最终 Python 验证套件均为 0 unexpected_blocks、0 real_http_requests、0 real_data_read_attempts；核验套件另有故意构造的 5 类负向控制，其两次 HTTPX 调用尝试在发出前被拦截，不能算真实调用。Node 浏览器验收使用预装运行库、已安装 Chrome、合成材料和模拟上游，仅绑定 127.0.0.1 的测试服务；未增加依赖，未请求模型。模型目录/设置浏览器日志与结果在本轮证据汇总中注明，不能冒充操作真实管理配置。

### 保留失败证据及未解决风险

- `fc93cc34`（核验 validation 根下）：主干目录测试 34 项因其自带隔离目录断言拒绝，属于新验证入口路径适配问题；不修改原断言，改为符合其要求的已批准路径。
- `.test-artifacts/report-audit-main-integration/c1f30216/`：早期入口中 Windows spawn 根选择错误，使跨进程发布测试失败；已在新验证入口修正导入顺序，最终 3 个进程均继承保护。该轮还出现会话保存的 WinError 5。
- `1b47e30a`：目录性能产物试图写到该次保护范围外，被保护器拦截；随后仅移动测试输出根，未放宽保护器或跳过原有测试。
- `716bd34b`：模型配置原子替换临时文件时出现 WinError 5；`bf031f45` 单项隔离复核仍观察到会话保存 WinError 5，另一项发布检查通过。
- 只读提取准确主干 c19b050 的 Python 运行源码，用同一最终验证入口隔离复核两项：**2/2 通过**。实际导入路径在 `.test-artifacts/audit-merge-main-baseline/source/`，来源清单在其父目录 `manifest.json`；结果 `source/.test-artifacts/report-audit-main-integration/d0e531b8/integration-backend-summary.json`。这是主干对照的一次观察，不能据此证明整合运行中错误的根因。
- 最终完整 107 项通过，但之前的 WinError 5 未解释、未修复。历史主干目录同步验收也曾记录会话保存 WinError 5；本轮同时见到配置原子替换失败。不能以重跑通过宣称问题消失，也不能仅凭相同错误码认定同一原因。没有顺手修改 sessions 或模型存储代码、添加重试或降低业务断言。

当前结论：**工程整合验证已完成，可将具体整合提交与上述已知限制交用户决定是否最终合入 main。** 量词登记延期决定沿用；临时文件访问错误仍需在交付时明确披露。未经用户最终批准，不移动 main。全篇质量与实际生产运行影响仍未验收。

质量风险为启动装配、配置及报告页面合并时误丢已有功能；以启动组合测试、核验及主干相关回归、前端测试和边界编译核对。报告准确性、完整性、主题覆盖和引用可靠性的真实影响尚不能由离线测试完全判断。速度风险为同时启用后台服务后的资源竞争或关停等待；本轮不改各自并发、额度和开关，真实延迟未测。验证通过不等于真实规模质量验收或最终 main 复验通过。

实际最终合入 main 需另获明确批准；届时重新核对主干、远端、工作树及运行进程，避免代码更新触发真实服务自动重载或数据副作用。回滚只能回退本次整合，不能覆盖其他任务或运行数据；回滚和清理也需相应授权。本阶段保留所有工作树和证据。
