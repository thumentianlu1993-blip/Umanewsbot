# PR 2 第二轮返修验收收据

本轮针对 Dot 对 `50a69158e3437f209542c840c69b87d23f357430` 的两项 finding，在同一工作树 `/Users/mentianlu/.codex/worktrees/result-coverage-pr2-20261130/umanews`、分支 `codex/result-coverage-pr2-20261130` 返修。PR 1 依赖仍为 `2f1da945a75f35381af87f4b382dad8830493ead`，其工作树未改动且干净。当前仅本地候选，待 Dot 独立复审。

## 结论及业务边界

- 美国平地合并根因：DRF 的赛后骑师只存在 `jockey_raw`，`jockey` 无条件取补表，导致 Golden Rod #6 Stand By Me 展示 Tyler Gaffalione。恢复开启后实际值取同场 chart `PratF`，以同场唯一姓名证据展开为 **Flavien Prat**；chart URL/SHA、补表旧值和冲突、姓名展开来源均沿 observation→revision→正式行 `raw_payload.field_provenance.jockey_evidence` 留存。
- Clark **#11 Original Sin / Luis Saez**、**#5 Dragoon Guard / Mario Gutierrez** 通过反向保护。后者 chart 为全名倒序，前者 PP 10 不可当节目号 11。四场全部 **38 匹实际出赛马**的骑师按原始 JRA/DRF/主办方资料独立核对，并在正式表及真实详情 HTML 断言；来源名单、节目号、名次及退赛仍检查。
- 补表不能覆盖实际 chart 骑师。同场姓名匹配唯一才展开；姓名多解保留 chart 原写法，缺实际证据为空。模拟冲突、空值、未知值、多解、关闭态和重复回放通过。关闭恢复开关保留旧取值，可能重现旧报名骑师问题，限制已写入 rollout。
- 周期新分支的可恢复数据异常产生 degraded 结果及内部 warning，含阶段、赛事、白名单化 reason、异常类型和复试时点；逐场可继续，旧 multisource/legacy 继续。已消耗的事件预算在尝试前计数，半执行出错仍保留；旧 multisource 只取剩余 19/18/17 等额度并排除恢复窗口，不把不安全场次退回旧写入。底层请求限额和 legacy 原配额不变。
- 数据库异常、内存错误继续上抛，不返回健康。影子损坏 JSON 用例仍 SQL 零写、网络零调用，不安全赛事仅 `review_data`。无新 beat、模型、迁移、来源主机或生产监控。

四场当前原件 / 历史失败原件 / 合成故障的边界保持不变。此次没有获取新公网资料，复用第一轮已获准留存原件。生产未核验、未恢复，具体缺项见 [证据矩阵](evidence_matrix.md)。

## RED / GREEN

所有本轮文件位于 `/Users/mentianlu/.codex/runtime/result-coverage-pr2-20261130/review-r2/`。

| 文件 | 说明 |
| --- | --- |
| `dot-riders-red.log` | Dot 提供的实际入口 RED 原文副本，SHA 与 `/tmp/uma-pr2-riders.Yw7XTP/riders.log` 相同。正式表和 HTML 均为 Tyler Gaffalione，断言失败；不冒充本代理独立 review。 |
| `red.log` | 旧候选上 8 项：4 场入口及边界、两种开启模式异常隔离、系统级错误。3 项暴露缺逐马字段来源（断言先遇 KeyError），影子/恢复两种模式均因 ValueError 未隔离失败。实际错误骑师的直接 RED 以上一条 Dot 原始收据为准。 |
| `green-first.log` | 修复后暴露测试把字段来源读成 source_refs；实际模型保存在 raw_payload。修正测试路径，不把此测试错误算产品 RED。 |
| `green-second.log` | 两条新部分成功测试漏注入离线 fetcher，登记未成功；已补注入，原 HTTP guard 始终禁止真实网络。 |
| `entry-green.log` | 中间 54 项专门入口测试通过（10.967 秒）；随后补影子损坏 JSON 用例，纳入最终回归。 |
| `regression.log` | **501 项，零跳过，104.963 秒，OK**，含最终 55 项 PR 2 专门测试；覆盖旧发现、美国字段/观察/工作流/发布、完整性、PR 1 和 PostgreSQL 并发。 |
| `impact-tools.log` | 28 项通过（0.090 秒）；新字段相关文件登记到真实原件测试 profile。 |

`pg-socket-setup-error.log` 是启动本地测试实例时缺 Unix socket 选项的环境失败，不计 RED；重启时显式指定专用 socket、56440 与空 listen_addresses 后才开始测试。自有 PostgreSQL 16 测试实例现已停止。

## 复跑命令

runner 仍固定本工作树及专用 UTF-8 PostgreSQL 测试库/用户，无生产连接；其 SHA 为 `31421e0b25ad716c2f2888e8f3713ac19e32aea370aa7dc59f433ed29b3dccaa`。最终命令：

```sh
/Users/mentianlu/Code/umanews/.venv/bin/python \
  /Users/mentianlu/.codex/runtime/result-coverage-pr2-20261130/run-pg-tests.py \
  stable.test_result_coverage_evidence \
  stable.test_result_coverage_replay \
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
  stable.test_race_data_sync_r0 \
  stable.test_us_workflow \
  stable.test_us_observation \
  stable.test_us_release \
  stable.test_us_pre_race
```

工具检查：在本工作树运行 `python -m unittest discover -s scripts/tests -p test_test_impact.py`。RED 使用同一个 runner，labels 为 `stable.test_result_coverage_evidence`、`stable.test_result_coverage_replay.ResultCoveragePeriodicTests.test_periodic_recoverable_error_does_not_stop_legacy_or_multisource` 和 `.test_periodic_system_error_is_not_reported_as_healthy`；历史 RED 是当时旧实现的记录，最终版本应为 GREEN。

没有运行远端 CI 或全仓测试，不把相关回归说成全量通过。旧权限用例预期拒绝和本地 staticfiles 提示不影响回归结论；公开 HTML 是实际 GET 后按行断言，不用 HTTP 200 代替业务验证。

## 原始摘要

`entry-receipts.json` 从最终日志提取 23 条 PR2 收据（包含重复回放，不累计为额外赛事）；四场结果仍为 11/8/11/12 行、各一退赛。fixture 原始文档 SHA 均重新校验无变化，只有人工核对的期待骑师字段补入 cases.json。`SHA256SUMS` 覆盖本轮 10 个日志及收据文件。

| 文件 | SHA-256 |
| --- | --- |
| `dot-riders-red.log` | `cdbe94df2d3a1b980ec85ebfcc9608e0672f07dca24ccc3e69eb27aea484eae8` |
| `red.log` | `5f29259c4dc0db0a30ed33125eeff8831d4d03334a5c317788b5472bc4cfa592` |
| `entry-green.log` | `bf3c6dcec28b8bbedbbb4d9ea523db1994234d6f453e700449a11d3585f058c5` |
| `regression.log` | `f7c21760b4a6c1bd956f1386a3f421458dec267182ad3b1dd77695a70f2ab04a` |
| `impact-tools.log` | `ef3704287b7b8f611d3a7dc38d8608a951a37860fb9f5fcebe6bd46d43d8289b` |
| `entry-receipts.json` | `dec8909885562f332e001074e528b1f557af33a288598903f39b5edeb18d1fee` |

最终候选 SHA 和逐文件哈希由阶段回复及 `review-r2/candidate.json` 绑定。工作树干净状态在提交后核验；没有推送、合并、部署、生产读写、外发生产样本或 PR 3。
