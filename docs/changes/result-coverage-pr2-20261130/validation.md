# PR 2 第一轮返修验收收据

本页保留 50a69158 候选的历史收据；当前第二轮返修结果见 [validation_r2.md](validation_r2.md)。

依赖基线：`2f1da945a75f35381af87f4b382dad8830493ead`。被退回初版：`d1bd506ab105385030aad9936f36f0556e7c17cc`。工作树：`/Users/mentianlu/.codex/worktrees/result-coverage-pr2-20261130/umanews`；分支：`codex/result-coverage-pr2-20261130`。PR 1 工作树仍在原 SHA 且干净，未修改或推送。

本轮返修通过 **434 项 PostgreSQL 回归，零跳过，94.536 秒**；随后新增一项实际恢复任务 T+15/T+30 边界测试，单独通过（0.272 秒）。当前 PR 2 专门测试共 47 项。另影响工具 28 项最终通过（0.085 秒）。不把初版 358 项或中间 46 项重复累计成最终覆盖数量。没有远端 CI、全仓测试或生产验收；最终共享交付时仍须按仓库测试范围规则判断完整 CI。

## 最终命令与隔离

runner 固定本 PR 2 工作树、PostgreSQL 16 专用 Unix socket、用户 `pr2_test` 和测试库 `test_pr2_results`（UTF-8，端口标识 56440、无 TCP）。runner SHA：`31421e0b25ad716c2f2888e8f3713ac19e32aea370aa7dc59f433ed29b3dccaa`。测试不获取真实网页，HTTP guard 禁止网络；真实公开资料在测试前单独取得。自有 PostgreSQL 测试实例已停止。

```sh
/Users/mentianlu/Code/umanews/.venv/bin/python \
  /Users/mentianlu/.codex/runtime/result-coverage-pr2-20261130/run-pg-tests.py \
  stable.test_result_coverage_replay \
  stable.test_result_coverage_evidence \
  stable.test_result_identity_replay \
  stable.test_race_data_sync_results \
  stable.test_race_multisource_jra \
  stable.test_race_collection_failures \
  stable.test_us_flat_results \
  stable.test_race_multisource_postgres \
  stable.test_race_data_sync_result_admission \
  stable.test_race_data_sync_providers \
  stable.test_race_data_sync_discovery \
  stable.test_race_multisource_enrollment \
  stable.test_race_multisource_coverage \
  stable.test_race_public_coverage \
  stable.test_race_coverage_queue \
  stable.test_race_coverage_recovery \
  stable.test_race_data_sync_r0
```

原始输出：`review-r1/regression.log`，`Ran 434 tests in 94.536s / OK`。与最终代码的差别只有后续增加的一项测试及注释/文档，不含后续功能修改。补充测试：

```sh
/Users/mentianlu/Code/umanews/.venv/bin/python \
  /Users/mentianlu/.codex/runtime/result-coverage-pr2-20261130/run-pg-tests.py \
  stable.test_result_coverage_replay.ResultCoveragePeriodicTests.test_recovery_task_waits_until_t15_then_rechecks_at_t30
```

结果在 `review-r1/timing-final.log`：`Ran 1 test in 0.272s / OK`。工具检查在当前工作树执行 `python -m unittest discover -s scripts/tests -p test_test_impact.py`。既有权限拒绝堆栈是预期用例；本地 staticfiles 提示不等于页面验收，详情 HTML 已实际逐马核对。

## 返修 RED 与业务证据

`periodic-red.log` 调用当时 `stable.test_result_coverage_replay.ResultCoveragePeriodicTests`（5 项）；`real-events-red.log` 调用当时 `stable.test_result_coverage_evidence`（4 项）。前者暴露任务未接入和部分行分类，后者暴露两个真实来源赞助全称不匹配。测试脚手架错误分别记录，不算产品 RED。最终候选复跑上述 label 应为 GREEN。初版其他 RED 保留在 runtime 根目录，说明见 [测试记录](test_cases.md)。

- 实际 `discover_future_race_data_sync_task` 验证新增影子 SQL 零写/网络零调用；原有发现行为与新增影子独立。两个开关全关零新增查询。
- T+14 不采、T+15 首查、T+25 未到期不重采、T+30 再查/分流；Retry-After 超过 T+30 时不越过；每轮 20 场预算，最久未检查轮转、同组优先级排序。
- 真 PostgreSQL 双连接：两 worker 补同一检查点只创建一条，另一 worker 得到 `checkpoint_already_exists`；登记和快照 CAS 并发继续通过。
- 分页影子窗口 26 场，实测一页 6 场/10 SQL；已绑定 1 场和 3 场均 11 SQL。没有生产规模压测，原有旧发现全分母查询仍保留；新增周期只查有界恢复窗口。
- 四场真实同场终报经明确合成故障→普通 task selector/worker→正式表→公开 HTML，行数 **130:11、587:8、593:11、604:12**，各 1 退赛；每匹马号、名称、名次、状态核对并验证一次 publication。

逐场原件、精确身份、获取时间及未验项见 [证据矩阵](evidence_matrix.md)。历史故障现场仍无原件；京都 runner 脚手架、本地 identity/policy、CAS/漏项/网络故障注入不冒充历史事实。TOBA 本次 403，回放用旧赛程行而非伪造终报。

## 原始收据

以下位于 `/Users/mentianlu/.codex/runtime/result-coverage-pr2-20261130/review-r1/`。结构化 `entry-receipts.json` 从两个最终测试日志提取 15 条 PR2 回执；原始日志保留原内容。该目录 `SHA256SUMS` 覆盖 44 个原始日志、脚本、资料和回执文件（候选索引另行保存）。

| 文件 | SHA-256 |
| --- | --- |
| `periodic-red.log` | `52a28040b2f318b9f451bc4b3d3c5c9551048b31956d2c503ec3514f93c8a74d` |
| `real-events-red.log` | `d827170158143e4d57d49178f93250ba5016da50442049a328817cab11e8e170` |
| `entry-final.log` | `65169df99089331abaa3de03c7ef539f256e6bb32eae28e3ec8169e8969b2b7b` |
| `regression.log` | `e329f71dad53b114bdecc1d01cf241a40a13ad5f07e71acae39be25e218a3c52` |
| `timing-final.log` | `0e61b43916eff86a1a2d323d6bc614176b4878208aa13247ca94346912928016` |
| `impact-tools.log` | `16d5bdf7ab50c0ded8eededdc142834534bcfcf86a7b095275e589e790fb2e8d` |
| `impact-tools-final.log` | `6bc79a01b57351d3ea1cb784183f77cf8b13175b299b343e4f4f56b00feca77a` |
| `entry-receipts.json` | `f6cacb3ef2cabc5393088facc8c5b7e0a1bb77a4cc414e85d1fe686a69af7a3b` |

获取收据及原件 13 组、fixture URL 映射 12 条均已重新校验 SHA。fixture 清单含一个 URL 编码别名，不视作额外独立证据。

## 交付状态

本地自查和必要回归完成，等待 Dot 在同一 review 上下文独立复审；没有自称独立验收通过。无推送、远端 PR、合并、部署、生产读写或 PR 3。候选 SHA 以阶段消息和 `review-r1/candidate.json` 为准，避免文档自引用哈希。关闭开关不会撤销既有登记/检查点或已发布结果；完整范围见 [回退限制](rollout.md)。

原始 JRA HTML 自带四处行尾空格；fixture 内 `.gitattributes` 仅对该原件关闭空格检查以保持字节/SHA 不变，其他差异 `git diff --check` 通过。补登记该元数据文件后复跑工具 28 项，无功能代码变更。
