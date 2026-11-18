# M2 W1：合成性能测算与复现工具

用户批准 W1 只读测算，create_job 中位数超过20秒时，可做纯局部缓存优化并另行提交。零真实模型、零真实HTTP、零真实data；不合入、推送或部署。

## 测量范围与当前状态

固定 Git 源码：M1前9d80c9eef8792c2e805f5bf14cb4040ef1ce56e9，M1收尾8fb5f613cfb54c8d597142feb8670ccfa835eb0c。均从 Git archive 提取后在独立 source 目录执行，不使用开发中持续变化的应用源码。计时包裹原函数，只计数和测时，不改返回值。

夹具完全合成：1倍248块、17878字符、583数字锚点；3倍744块、53634字符、1749锚点。每组至少5次；保留逐次数据、中位和最大值。测 create_job、_guard 两次直接指纹、完整 C 回执校验及 coverage_classifications 子耗时、重复校验同一完整回执。最后一项不是实际 C 纠正轮次或模型稳定性测试，不测质量。

原始目录：`.verification/postwrite-target-offline/validation/da62a78b/m1-b3-cases/`。当前长测量还在运行，3倍当前组尚不足5次，W1最终测算未完成；本提交交付复现工具和已形成的有效小组数据，不把未完数据当作正式结果。缓存优化及完整测算将在独立提交继续交付。

| 源码 | 尺寸 | 次数 | create中位/最大秒 | C完整回执中位/最大秒 | 重复同一回执中位/最大秒 |
|---|---|---|---|---|---|
| M1前9d80c9e | 1倍 | 5 | 1.506/1.525 | 0.066/0.071 | 0.075/0.078 |
| M1前9d80c9e | 3倍 | 5 | 11.185/11.208 | 0.355/0.391 | 0.383/0.401 |
| M1当前8fb5f61 | 1倍 | 5 | 40.264/41.331 | 15.874/16.613 | 16.144/16.534 |

当前1倍 create 中位数超过20秒，已经触发用户批准的纯局部缓存优化条件。3倍组在满5次前不出最终统计。主测量的每组重复顺序执行；期间同机有其他离线开发验证，不是独占空闲机器，不能当线上延迟保证。

## 验证工具与影响

完整回归 `.verification/postwrite-target-offline/validation/01a28d6d/summary.json`：989项Python、155项Node、边界及编译检查全通过；实际父提交4项业务断言失败、错误0；3个独立变异抓住、错误0；63个源码哈希与提交回读逐个核对。真实HTTP/数据读取/模型token均0。

| 要求编号 | 原文出处 | 测试全名 | 实际父提交bf6fafa | 本提交 |
|---|---|---|---|---|
| W1-01 | M2 W1/PERF-01 | `tests.test_report_audit_m2_w1.W1Tests.test_fixture_has_exact_blocks_characters_and_minimum_anchors` | 业务断言失败 | 通过 |
| W1-02 | M2 W1/PERF-01 | `tests.test_report_audit_m2_w1.W1Tests.test_measurement_uses_median_and_maximum_of_all_five_runs` | 业务断言失败 | 通过 |
| W1-03 | M2 W1/PERF-01 | `tests.test_report_audit_m2_w1.W1Tests.test_fewer_than_five_repetitions_cannot_be_final_evidence` | 业务断言失败 | 通过 |
| W1-04 | M2 W1/PERF-01 | `tests.test_report_audit_m2_w1.W1Tests.test_unapproved_fixture_scale_is_rejected` | 业务断言失败 | 通过 |

四项新测试分别验证精确夹具、五次中位/最大统计、不足五次不能出最终统计、拒绝未批准尺寸；在实际父提交上必须为业务断言失败。工具只读源代码，生成物全部在批准的隔离验证目录。现有测试断言未改。

质量：暂未发现直接影响；本提交不改生产代码、提示词或规则。验证结果只说明工具按原函数测量，不能代替真实C/B效果验收。速度：测量不会加入生产路径；特定条件下必然发生本机CPU和磁盘占用，原始大夹具会耗时较长，已与开发工作分开执行。

主测量启动后宿主开发文件发生变化；固定 source 副本逐文件哈希可核对，但宿主 source_unchanged 检查不能作为通过。本项最终回归另在稳定源码上执行并保留匹配提交的 source_sha256。
