# 报告核验 v1.3：M2 总交接

2026-11-18。本地工程实施和离线自测交接，**生产仍 NO-GO**；本 M2 尚待 Claude 逐提交复验。工程检查不能代替正式报告质量验收。

## 授权、基线与隔离

用户明确批准：“批准上述 W0–W7 范围及 D-1～D-6 默认设计，每项自测通过后可以各自提交；W1 超过20秒阈值可按申请做纯缓存优化并单独提交，W2可按申请移植。”一次批准连续实施，没有逐项再申请。没有扩展到 S1、S3–S8、真实 C/B 或特定样本规则。

固定基线 `8fb5f613cfb54c8d597142feb8670ccfa835eb0c` 的 T1–T3 已由用户提供的本里程碑要求文件第1部分确认通过，B1阻断解除。M2 工作树 `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web`，分支 `codex/feature-postwrite-m2`。W2 先在独立 BUG 工作树提交 `2d838bfdb3f7d8927409e02998d34239ce3df219`，再移植为本链 `b97071a`；保留 M1、主工作树和其他未提交工作。

固定聊天名称按用户要求保持“报告核验 v1.3｜逐条接收、数字与身份核对”。分支名称描述任务类别，不随进度创建新授权。

## 提交与稳定证据

| 工作项 | 提交 | summary | commit-readback | 源码哈希数 |
|---|---|---|---|---|
| W0 | e88c922539ef28457112c06983ad4066ba57c8d2 | .verification/postwrite-target-offline/validation/4d12628d/summary.json | .verification/postwrite-target-offline/validation/4d12628d/commit-readback.json | 45 |
| W1测算工具 | 4b1ebf4fec444749160ff00ece15ba6092dcd344 | .verification/postwrite-target-offline/validation/01a28d6d/summary.json | .verification/postwrite-target-offline/validation/01a28d6d/commit-readback.json | 63 |
| W2 | b97071a4698d47dd16a544db7a6604a38331cfca | .verification/postwrite-target-offline/validation/7276fb15/summary.json | .verification/postwrite-target-offline/validation/7276fb15/commit-readback.json | 48 |
| W3 | 7acb5af0cba77651c1847bde0164f54b4c95019a | .verification/postwrite-target-offline/validation/c09113f1/summary.json | .verification/postwrite-target-offline/validation/c09113f1/commit-readback.json | 53 |
| W4 | f38f61836ce4dddb511bceda4ca713b11f6b25d1 | .verification/postwrite-target-offline/validation/07ae927a/summary.json | .verification/postwrite-target-offline/validation/07ae927a/commit-readback.json | 59 |
| W5 | bf6fafa1181f2884e5bb7d17e233dd7e52a5b581 | .verification/postwrite-target-offline/validation/3951c910/summary.json | .verification/postwrite-target-offline/validation/3951c910/commit-readback.json | 61 |
| W6 | 890226a7287625bb2db96d51eece477b40ff99dd | .verification/postwrite-target-offline/validation/052d7030/summary.json | .verification/postwrite-target-offline/validation/052d7030/commit-readback.json | 67 |
| W1纯缓存 | 168fdfd6eb2840d32c8bfd93f5cf1eb274d0aebb | .verification/postwrite-target-offline/validation/ff03d748/summary.json | .verification/postwrite-target-offline/validation/ff03d748/commit-readback.json | 67 |

W7 的准确提交号、本次最终 summary 和回读位置写入本地 `.verification/postwrite-target-offline/validation/m2-final-delivery.json`，避免提交文件包含自己的循环哈希。交付回复也列出 W7 提交号。W1 测算工具与纯缓存优化分开提交；其余每项一个独立提交。时间顺序为 W0→W2→W3→W4→W5→W1工具→W6→W1缓存→W7；W1长测量未阻塞其他独立开发。

需求总表及各工作项子表：`docs/report-audit-m2-requirements-tests.md`。D7 的24个行为组与45个用例ID：`docs/report-audit-behavior-test-matrix.md`；逐行保留旧条款。W6 提交早于长测量结束，其 PERF 说明是当时状态，最终测量以本交接和更新后的 W1 文档为准。

## 实现结果与影响

- W0：恢复历史批次的真实父基线，T4/T6守卫拆成9个独立变异。部分新测试是父提交也通过的旧行为保护，明确标识，没有用导入错误充作业务失败。
- W2：目标报告重命名只改显示名称，不改固定正文和核验绑定。普通版本仍沿用原H1行为。名称与正文H1可能不同，这是用户已确认的取舍，界面有说明；暂未发现直接正文质量或生成速度影响。
- W3：仅管理员可创建独立修订，原所有者、材料访问及凭证校验继续生效；新 job、新账本、新规则。机械沿用或只补新增字段均保留旧证据，不能换来源或缩群体。规则升级后需要重新交B，特定条件下必然增加成本和等待；本次假collect验证，不触发真实重核。误读新旧结果仍可能发生，由修订标识和独立记录缓解。
- W4：独立持久化暂停状态，服务端管理员校验；获取槽位后、实际发送前复查。暂停不取消在途、不花未派发额度，不阻止首次正文写作。总模式关闭仍按已入历史的待挂载标记恢复一次。生产时特定条件下必然增加暂停等待；本次离线证明未新增派发、在途可保存，不测真实网络耗时。
- W5：新规则 `target-rules-v1.3.6`；`REPORT_AUDIT_RANGE_ENABLED=false`，创建时冻结，之后改变配置不改变旧任务，补核须独立修订。未覆盖词及关闭功能保留 not_evaluated/null，不借用歧义或相符；范围、比较、客观和原意独立保存。质量上，特定条件下必然没有范围结论；区间估计与少数宽阈值仍可能漏细微失真。关闭时不增加主观范围模型派发；启用后完整分片的新增等待尚未测。
- W6：文档和自检，不改生产流程。暂未发现直接报告质量或速度影响；映射仍可能遗漏语义，24行/45用例、unittest加载器和删测试变异只能控制结构，不能替代人工判断。
- W7：聚合需求、证据、未处理项并回读各提交；暂未发现直接运行时影响。

### W1 性能与缓存

原始5次测量已完成：M1前建任务中位1.506/11.185秒（标准/3倍）；M1收尾中位40.264/1180.709秒；缓存后当前代码以相同冻结v1.3.5输入测得8.790/75.466秒，最大8.954/76.282秒。标准/3倍manifest分别从重复计算降为1次。旧源码与当前代码还包含M2新增功能，因此不把全部时间差归因缓存；完整逐次数据、阶段累计耗时在W1文档。

另测原生局部纠正：标准247条中保留246条、3倍743条中保留742条，只重验1条，5次中位0.283/1.709秒、最大0.299/1.751秒；兄弟条目和结果哈希不变。完整回执重复压力校验与局部纠正分开，不含模型修正或协调器调度。

两种尺寸实际未缓存/缓存完整任务JSON字节相等；manifest、job.frozen和完整记录的三个哈希相等。创建阶段还没有B子任务，不拿空tasks充作已执行B快照证据。_guard完整检查保留；全栈指纹补测为M1前6次、M1收尾8次，直接/嵌套、累计耗时另列。3倍建任务和完整C回执仍慢，未扩大算法优化。

原始测量在da62a78b/m1-b3-cases；固定Git副本407/413文件回读一致。宿主在开发中变化，原始宿主summary的source_unchanged为false，不把它当稳定源码通过凭证；两份固定副本的测量、原生纠正、全栈_guard计数及五次数据单列，工作负载HTTP/真实data读取均0，见measurement-process-readback.json。稳定源码回归与67个源码哈希对应ff03d748。缓存证据在bf4d8345/cache-optimization。

缓存仅本次 create_job 的局部变量，有效输入为当前正文哈希和协议契约指纹；每次调用重新计算，正文或契约变化即重新生成，不跨请求、进程或磁盘持久化。未改规则、结构、纠正键、额度或 _guard 检查。增加的局部引用和清单占用随函数结束释放，特定条件下必然有少量同时存活内存；峰值未测。完整记录字节一致范围内暂未发现质量影响。

## 验证边界

各项稳定回归记录见上表。本次W7完整命令为 `python -B scripts/run_report_audit_offline_tests.py --suite related --checks --frontend --m2-evidence w7`。最终验证：1003项Python、155项Node全通过；分层、编译、源码不变与证据完整性检查通过。实际父源码上4个方法为业务断言失败，3个独立变异均被抓住，错误0。最终summary和准确提交回读由m2-final-delivery.json定位。

W0–W6及W1缓存的全部验证源码由Git回读逐个校验；W7的70个源码摘要也在提交前比对暂存区、提交后再次回读。总需求表逐项列90个Python方法及新增Node用例，父提交通过的旧行为保护有明确原因。

每项均运行完整相关回归、Node、分层、编译及准确父源码对照。父源码由 Git archive 提取，明确覆盖同一份新测试；变异只在独立副本改一个守卫点，保留源码清单、差异、业务失败和错误数。文档含父提交通过的回归项理由，不把它们当作新增行为证明。此前失败、中途修订源码或脚本参数遗漏的证据保留，不当作最终通过凭证。

W2/W3/W4/W5 的 Chromium 证据分别属于其准确提交；UI后来只对新版本追加分支，旧Node回归继续通过。合成DOM不是完整页面人工验收。W3另有创建后挂载失败、幂等重试恢复的补充证据。各次临时静态服务只绑定127.0.0.1，验收后已停止，没有启动应用。

真实外部HTTP、真实数据读取和真实模型token在有效验证工作负载中为0。隔离器另有故意被拦截的HTTP/真实data读取负对照，只验证防护有效，未真正访问其内容；不把负对照计数混入业务调用计数。Python审计钩子与HTTPX守卫不是操作系统沙箱；Node固定合成脚本也不继承Python钩子。

## 发现但未处理、未验证

1. U01，既有旧版接口缺规则版本字段：v1.3.3–v1.3.5 job_view 没有返回前端识别规则所需的 protocol_contract，可能使部分数字、错人提示显示不全。本次仅新v1.3.6带齐元数据，旧任务保持原接口行为，未扩大修复。
2. U02，历史持久化窗口：非target_id路径先保存会话再写历史，若在两次写之间崩溃，标记只在会话，恢复扫描不处理；MODE-OFF-01仅证明已写入历史的标记，不宣称这个窗口已修复。
3. U03，生产关停宽限未核实；recover_pending_target_audits 中途取消安全性未核实；不得把“推测可恢复”写成验证通过。
4. U04，POSIX目录同步与实际断电、长Markdown/完整页面性能、真实C/B字段与语义稳定性仍未验证。S1、S3–S8不在授权内。
5. U05，版本化C/B提示词与既有可编辑提示词目录分离；其当前不能由既有设置页编辑是代码事实，本次不扩大设置/权限目录，未覆盖自定义值。
6. U06，旧v1.3.5数量修订对平台派生 id/count_method 的严格相等检查存在潜在兼容限制，来自静态检查，未完成旧路径专用重现；新v1.3.6的原口径派生字段适配已验证，不扩改旧路径。
7. U07，范围夸大未验证；范围开关未启用，人工样本、启用批准、正式验收批准仍须分别取得。5份真实报告、至少40条明确答案对照与额外歧义/故障样本等原正式门槛未由本次离线测试替代。G04不能宣称全通过。
8. U08，大夹具的建任务及C完整回执校验仍有明显本地耗时；本次只做已批准的清单去重复，不扩展算法、字段或规则优化，详见W1测量。

### 配置与历史批准依据

本M2的config.py、.env.example改动属于W3–W5已列文件及当前整份批准，已说明“此修改会影响部署或运行环境”，不代表实际部署或启用。`.gitignore`本M2未修改；此前用户逐字批准“上述 F6 范围及 .gitignore 修改，继续保持零真实模型调用”。F1–F6继承自9914fa8并已由用户提供回执确认复验通过；早期config/.env申请全文本次未重新定位，不补写未经恢复的申请细节。

## 操作声明与下一步

零真实模型调用；未合入、未推送、未部署；未操作真实 data/；未启用范围或总模式开关；未重写旧提交。没有新依赖，没有碰其他工作树的未提交改动。

交Claude按实际提交链复验本次代码和证据，特别关注新旧协议、暂停/租约/额度、修订材料不变及缓存完整字节对照。Claude通过后仍需用户另行决定是否进入main整合；整合前须针对准确main提交重新核查并取得授权。

## 各项改动文件

### W0 改动文件

- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/docs/report-audit-m2-w0.md`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/scripts/run_report_audit_offline_tests.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/tests/test_report_audit_m2_w0.py`

### W1测算工具 改动文件

- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/docs/report-audit-m2-w1.md`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/scripts/measure_report_audit_m2_perf.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/scripts/run_report_audit_offline_tests.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/tests/test_report_audit_m2_w1.py`

### W2 改动文件

- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/services/report_history.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/docs/report-audit-m2-w2.md`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/scripts/run_report_audit_offline_tests.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/static/js/features/report.js`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/tests/test_report_audit_m2_w2.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/tests/test_report_audit_m2_w2_frontend.js`

### W3 改动文件

- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/core/config.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/routers/survey.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/schemas/report_audit.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/services/report_audit_jobs.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/services/report_audit_revisions.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/services/report_history.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/services/report_versions.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/storage/report_audit_revisions.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/docs/report-audit-m2-w3.md`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/scripts/run_report_audit_offline_tests.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/static/js/features/report-postwrite-review.js`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/static/js/features/report.js`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/tests/test_report_audit_m2_w3.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/tests/test_report_audit_m2_w3_frontend.js`

### W4 改动文件

- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/.env.example`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/core/config.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/routers/settings_api.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/schemas/report_audit.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/services/report_audit_control.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/services/report_audit_jobs.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/storage/report_audit_control.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/docs/report-audit-m2-w4.md`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/scripts/run_report_audit_offline_tests.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/static/js/features/settings.js`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/tests/test_report_audit_m2_w4.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/tests/test_report_audit_m2_w4_frontend.js`

### W5 改动文件

- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/.env.example`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/core/config.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/schemas/report_audit.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/services/report_audit_jobs.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/services/report_audit_packing.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/services/report_audit_registration.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/services/report_audit_results.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/services/survey_service.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/storage/prompts.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/docs/report-audit-m2-w5.md`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/scripts/run_report_audit_offline_tests.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/static/js/features/report-postwrite-review.js`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/tests/test_report_audit_m2_w5.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/tests/test_report_audit_m2_w5_frontend.js`

### W6 改动文件

- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/docs/report-audit-behavior-test-matrix.md`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/scripts/check_report_audit_m2_delivery.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/scripts/run_report_audit_offline_tests.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/tests/test_report_audit_m2_w6.py`

### W1纯缓存

- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/app/services/report_audit_jobs.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/docs/report-audit-m2-w1.md`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/scripts/run_report_audit_offline_tests.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/tests/test_report_audit_m2_w1.py`

### W7

- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/docs/report-audit-m2-handoff.md`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/docs/report-audit-m2-requirements-tests.md`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/tests/test_report_audit_m2_w7.py`
- `C:/Users/admin/.codex/worktrees/postwrite-m2/survey-web/scripts/run_report_audit_offline_tests.py`

## M2复验后的补修注记

2026-11-18回执确认原9个提交的证据及父子关系真实；N1/N2须合入前补修，整体仍NO-GO。补修状态与新命令见docs/report-audit-m2-review-fixes.md；原提交表和历史数字保留。

当前默认相关回归用合成元数据测试证据对账，不依赖本机忽略文件。真实历史对账须显式执行check_report_audit_m2_delivery.py --evidence-root <validation目录>，缺证据失败。父对照须明确指定提交前--evidence-parent或提交后--evidence-subject；旧文中省略参数的命令是当时运行记录，不是当前提交后复现入口。

N1补修使用共用目标契约提示词选择器；版本化正文、自定义值、冻结A和旧任务保护的具体测试与复现命令见docs/report-audit-m2-review-fixes.md。补修保持独立提交，整体NO-GO不变。
