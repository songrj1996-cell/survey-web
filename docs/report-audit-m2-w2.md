# M2 W2：重命名保护交接

日期：2026-11-18。状态：本地实现与离线验证完成，待 M2 统一 Claude 复验；生产 NO-GO。

## M2 移植复核

原 BUG 分支提交 `2d838bfdb3f7d8927409e02998d34239ce3df219` 已按批准移植到
`C:\Users\admin\.codex\worktrees\postwrite-m2\survey-web`，分支 `codex/feature-postwrite-m2`。
**移植提交的实际父提交是 `e88c922539ef28457112c06983ad4066ba57c8d2`**。运行器保留 W0 基线分离及九个变异，新增 W2 自己的套件、三个变异和合成 DOM 页面；没有混入 W1、W3–W7 代码。

移植后的最终证据为本工作树 `.verification/postwrite-target-offline/validation/7276fb15/`：
930 项 Python、142 项 Node 全通过；原协议回归、分层、编译、源码不变、证据完整性通过。
针对上述实际父提交重跑同一份新测试：8 方法中 7 失败、1 项旧行为保护通过，9 条失败记录含 subTest，错误 0。
三个单点变异再次被业务断言捕获。下文 BUG 分支的证据保留作来源记录，不代替本次父提交验证。

浏览器九项结果复用前，逐字节比较本次 `m2-browser/index.html` 与实际观察页面的夹具哈希，并核对完整 report.js 哈希相同；
复用依据和原证据绝对路径保存到 `7276fb15/m2-browser/browser-result.json`。本次复用没有启动静态服务。
提交回读位于 `7276fb15/commit-readback.json`，核对六个文件及本次验证源码哈希。

## 授权与范围

用户批准 W0–W7 全范围、D-1～D-6、每项自测通过后独立提交及 W2 移植。
本项为 BUG；分支 `codex/bugfix-postwrite-target-rename`，工作树
`C:\Users\admin\.codex\worktrees\postwrite-target-rename\survey-web`，实际父提交 `8fb5f613cfb54c8d597142feb8670ccfa835eb0c`。

六个文件：`app/services/report_history.py`、`static/js/features/report.js`、
`scripts/run_report_audit_offline_tests.py`、`tests/test_report_audit_m2_w2.py`、
`tests/test_report_audit_m2_w2_frontend.js`、本交接。未改既有测试文件或业务断言。
运行器额外纳入原有 `tests/test_report_version_history_export.py`，只读验证旧重命名与导出行为。

## 行为

- `report_audit.protocol` 为目标协议，或已绑定 job 的版本只更新 title，保留正文 H1、正文哈希与冻结素材。
- 历史、会话镜像、临时重跑会话均走同一个重命名函数；混合目标/普通版本逐版本处理，顶层跟随活动版本。
- 前端原 `applyRenamedReport` 也会替换 H1，本次明确授权一并修复：目标上下文只更新名称，普通报告沿用原行为。
- 审阅标题显示所选版本名称；重命名后显示“名称已更新，固定正文及导出正文中的标题仍为原名”。
- 名称不成为身份键；job、版本、正文及修订绑定均不由名称重建。
- 导出函数不改：历史文件名取 title，会话文件名从正文 H1 提取，内容仍为固定正文。

## 需求—测试对照

Python 完整前缀：`tests.test_report_audit_m2_w2.W2Tests.`。

| 要求 | 方法 | 实际父提交 | 当前 |
|---|---|---|---|
| RENAME-01：历史与会话正文、job 文件、冻结来源不变 | `test_RENAME_01_target_body_binding_job_and_session_stay_fixed` | 失败 | 通过 |
| RENAME-01：真实 spawn 重载仍绑定旧正文、新名称 | `test_RENAME_01_real_process_reload_keeps_binding_and_selected_name` | 失败 | 通过 |
| RENAME-01：真实继续入口通过绑定，无模型派发 | `test_RENAME_01_continue_entry_uses_the_real_binding_without_a_model_call` | 失败 | 通过 |
| RENAME-02：混合版本及两个活动版本分支 | `test_RENAME_02_mixed_target_and_quick_versions_follow_their_own_rules` | 失败 | 通过 |
| RENAME-03：两种下载文件名及内容 | `test_RENAME_03_history_filename_new_session_filename_old_bodies_equal` | 失败 | 通过 |
| 仅 job_id 标记的来源也保护正文 | `test_target_binding_without_protocol_still_protects_body` | 失败 | 通过 |
| 运行中租约与结果记录不随名称改写 | `test_completed_results_and_running_lease_are_never_renamed` | 失败 | 通过 |
| 普通版本 H1、非法文件名字符及空白清理 | `test_plain_legacy_rename_and_sanitization_keep_original_behavior` | 通过，旧行为保护 | 通过 |

Node 文件 `tests/test_report_audit_m2_w2_frontend.js` 的三个命名测试分别保护目标正文/绑定、普通 H1 和说明/所选版本名称。
实际父提交出现 409 的响应保留在父日志及断言中，不用 mock 被测绑定函数来伪造 409。
子进程失败用 exitcode 断言记录；父提交 8 方法中 7 失败、1 通过，9 条失败记录含 subTest，测试错误为 0。

## 验证

命令：

```powershell
python -B scripts/run_report_audit_offline_tests.py --suite related --checks --frontend --m2-evidence w2
```

最终证据：本工作树 `.verification/postwrite-target-offline/validation/4035c10e/`。
**921 项 Python、142 项 Node 全通过**；分层、app/改动源码编译、源码不变、证据完整性、父提交及变异检查通过。
实际父提交由 CLI 在 app 导入前读取 Git 对象；每个子进程记录真实导入路径、同一测试哈希、源码清单及日志。

三个变异各只改一个守卫点：

| 变异 | 改坏内容 | 捕获结果 |
|---|---|---|
| mutation-0 | 版本快照不再保护目标正文 | 6 个 Python 方法失败，8 条记录，错误 0 |
| mutation-1 | 非版本化、已绑定 job 的来源仍替换 H1 | 1 个 Python 方法失败，错误 0 |
| mutation-2 | 前端仍替换目标正文 H1 | Node 业务断言失败，Python 错误 0 |

真实 Chromium DOM 9 项通过，使用实际 `renderReportWorkspace`、`renderPostwriteAudit` 和重命名函数；
与本项无关的页面功能使用合成 stub，不冒充整站验收。浏览器原始结果在 `ed4731f3/m2-browser/browser-result.json`；
最终目录复用前逐项核对页面及 report.js 哈希，记录在 `4035c10e/m2-browser/browser-result.json`。
临时服务仅绑定 127.0.0.1、只服务合成目录，验收后停止。

首轮 `1a065d7b` 的既有 Node 测试夹具不提供 closest，前端失败；增加可选方法访问后修正。
`ed4731f3` 的 920 Python/142 Node 及 DOM 通过；之后补实际继续入口，`082e8242` 扩大到 921 项。
再增强已完成结果的检查，先由真实合成 C/B 流程保存 supported 结果后再改名，`4035c10e` 同样全部通过。
历史失败和中间证据均保留。提交后 `commit-readback.json` 保存准确提交、六文件及验证源码哈希对照。

## 影响与边界

质量：合成测试证明正文、来源、已保存 job 与绑定不因重命名改变。界面新名与旧 H1 的差异必然存在，
已按确认方案明确提示；这仍可能使读者误读导出名称，不能宣称无使用代价。
速度：没有新增模型请求、重试或后台阶段；只增加逐版本条件判断及一条说明节点，未单独测量运行时耗时。
真实报告质量、长 Markdown 性能及正式导出环境未验收。

本轮真实模型 token、正常工作负载 HTTP、真实数据读取尝试均为 0；负控拦截另计。
Python 守卫不是 OS 沙箱，Node 为固定合成测试。未启用开关，未合入、推送、部署或操作真实 data/。
W2 移植进 M2 后仍须按移植提交的实际父提交重做证据；本分支的父提交结果不冒充移植后的结果。
