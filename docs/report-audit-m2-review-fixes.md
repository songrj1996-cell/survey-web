# M2复验补修：N1/N2

授权：用户批准此前列明的10个文件、N1/N2补修、隔离验证及各项自测通过后独立提交。基线8ad11080d3926b19dc537a6d1a9170b102d80d51；分支codex/bugfix-postwrite-m2-review；独立工作树postwrite-m2-review/survey-web。按最新主工作树RULES执行，未同步main或修改规则文件。

## N2：可移植回归与明确父对照

默认W7回归不再读取被忽略的本机历史文件。原方法名保留，职责改为用完整合成summary/readback验证独立对账算法；实际历史文件只在显式交付审计读取，缺失或不一致报失败，没有skipTest。

显式审计命令：`python -B scripts/check_report_audit_m2_delivery.py --evidence-root <实际validation目录>`。省略该参数仅检查24行对照表，并明确输出历史证据审计未执行，不能把这项当真实证据已核对。

父对照不再猜测HEAD：提交前使用`--m2-evidence n2 --evidence-parent 8ad11080d3926b19dc537a6d1a9170b102d80d51`；提交后在对应提交的干净检出使用`--m2-evidence n2 --evidence-subject HEAD`。参数二选一；subject模式先核对当前跟踪源码与目标提交，再取目标提交的实际父提交。未指定或同时指定均拒绝。标准完整回归无需历史证据参数：`python -B scripts/run_report_audit_offline_tests.py --suite related --checks --frontend`。

首轮自测通过：1011项Python、155项Node，父版本8项业务失败且0错误，4处独立变异均被抓住。显式CLI另发现直接脚本启动的模块路径问题，已在批准的检查脚本内补齐入口路径；最终结果以源码一致的summary为准。提交前记录实际父提交失败、四处独立变异、完整回归与源码哈希。提交后在无.env、无旧.verification的临时Git克隆重新验证准确提交及subject模式。验证目录限定本工作树.verification/postwrite-target-offline/validation/；DATA_DIR、日志、设置、提示词、用户/登录及所有新增核验目录均由运行器覆盖到sandbox。不启动应用、不导入app.main；所有模型请求由隔离器拦截或使用假collect。

N2质量/生成速度：暂未发现直接报告运行时影响，本项只改工具、测试与文档。工程风险为默认回归不再证明本机历史对账；以显式对账门禁、缺证据失败及合成正反例控制。未用skip或复制旧证据使干净检出冒充通过。

## N1：按目标契约选择修订提示词

已抽出app/services/report_audit_prompts.py共用选择函数；新报告和新修订均依据冻结目标契约选择C/B。create_job仅在明确audit_revision存在时重选，普通任务保留调用方传入提示词。补充A从原任务冻结值原样传递，不重读当前A；首次写作A继续沿用原调用参数。未修改模板正文、版本发布表、API允许版本、模型路由、调用额度或旧任务。

定向6项方法已通过。tests/test_report_audit_m2_review_fixes.py中N1Tests逐项为：

- test_N1_reuse_to_v135_and_v136_matches_native_report_templates：沿用登记的修订与真实新报告入口采用同版正文。
- test_N1_v12_supplement_to_v134_v135_uses_real_target_templates：v1.2补字段升级到v134/v135。
- test_N1_v133_supplement_to_v134_v135_uses_real_target_templates：v133只有旧版分类时，显式补字段升级到v134/v135。
- test_N1_saved_custom_target_C_B_are_used_without_rewriting_catalog：尊重已保存自定义C/B，提示词目录字节不变。
- test_N1_frozen_supplement_A_old_job_body_inputs_routes_and_lifetime_budgets_stay_exact：冻结A、原任务字节、正文/材料/路由/归属、终身额度不变；新调用账本为空。
- test_N1_new_report_legacy_and_all_six_versions_keep_their_templates_while_revision_switches：v1.2和v131–136新报告选择逐一核对，首次A参数不变。

以上读取隔离目录里的实际版本化模板正文，无KEY/C/B占位符替代判断。新增测试不继承旧测试类，避免重复计数。旧测试断言无需修改。最终完整回归、实际父提交与变异结果以本轮summary.json为准。

N2提交32603d2cdb81e247c877a10cb38aa07510ea3d5d；提交前证据48292950/summary.json及commit-readback.json的72份源码摘要与提交一致。后续N1提交前使用--m2-evidence n1 --evidence-parent 32603d2cdb81e247c877a10cb38aa07510ea3d5d；提交后使用--m2-evidence n1 --evidence-subject HEAD。三个独立变异：把v135登记提示词错配到v134、仅为v136修订重选提示词、把冻结A替换成当前A。

Windows干净克隆注意：克隆必须完全来自指定提交，不复制.env或原M2历史.verification。过深的克隆嵌套会触发本机路径长度限制；失败记录保留。验证可将克隆中validation目录链接到本工作树validation内新建的独立短目录，运行时令r.EVIDENCE=r.EVIDENCE.resolve()，再调用r.main([...])。该安排只配置临时证据位置，不编辑克隆源码、不放宽guard、不复制历史证据，subject仍严格核对源码并取真实父提交。实际克隆和运行结果记录在本轮验证目录最终交接JSON。

N1质量：跨版本修订必然切换到目标提示词，判定可能随正确版本的规则变化；准确性、分类完整性、覆盖和引用判断的真实影响缺模型证据，不能承诺提升幅度。速度：提示词选择增加修订创建时的少量本地JSON读取，未测真实生产耗时；更严格字段可能增加模型补正和等待，真实幅度未知；不增加平台自动请求上限，不触发真实重核。

## 边界与待决项

零真实模型调用，不合入、不推送、不部署、不操作真实data/。范围开关保持默认关闭。N3两条测试建议、N4暂停冗余/异常路径测试、N5弱映射不在本轮补修范围；原U01–U08继续保留。

O1需知情：v1.3.6关闭范围开关时，Python仍核算精确人数/分母，但不追加范围词与精确人数不符的问题。这是现方案取舍，本轮不改。整体仍NO-GO，待Claude对本次补修逐提交复验；不代表正式质量验收通过。
