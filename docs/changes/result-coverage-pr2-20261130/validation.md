# PR 2 验收收据

依赖基线：`2f1da945a75f35381af87f4b382dad8830493ead`。工作树：`/Users/mentianlu/.codex/worktrees/result-coverage-pr2-20261130/umanews`；分支：`codex/result-coverage-pr2-20261130`。仅列该基线之后的 PR 2 差异；PR 1 工作树未改动。

本轮在隔离 PostgreSQL 16 上最终通过 **358 项、零跳过**（57.960 秒），含 PR 2 新增 27 项。另测试影响工具 28 项通过。没有运行远端 CI 或全仓全量测试；settings 变更在最终交付时仍应按仓库规则判断全量 CI，不以此局部结果冒充全量通过。

## 最终命令

`run-pg-tests.py` 固定指向本 PR 2 工作树、专用 Unix socket、用户和测试库，内容及 SHA 一并留存。不可改成生产环境参数。

```sh
/Users/mentianlu/Code/umanews/.venv/bin/python \
  /Users/mentianlu/.codex/runtime/result-coverage-pr2-20261130/run-pg-tests.py \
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
  stable.test_race_coverage_recovery
```

结果：`Ran 358 tests in 57.960s / OK`。日志中 PermissionDenied 为既有后台权限用例的预期拒绝，`staticfiles` 提示来自本地未 collectstatic，不影响测试通过；公开详情 HTML 已在 Django Client 中实际断言。

历史 RED 的调用范围如下（沿用同一个 runner；类中的用例数随实施增加，具体当时结果以原始日志为准）：

```sh
# red.log：最初完整新增模块，含随后修正的夹具拆除错误
python run-pg-tests.py stable.test_result_coverage_replay
# coverage-red.log：4 个报告合同用例；public-boundaries-red.log：当时扩充后的 11 个用例
python run-pg-tests.py stable.test_result_coverage_replay.ResultCoverageReplayTests
# us-path-red.log：当时 3 个目录路径用例
python run-pg-tests.py stable.test_result_coverage_replay.USResultPathRecoveryTests
# final-scope-red.log：最后补充的范围隔离与四场兼容用例
python run-pg-tests.py stable.test_result_coverage_replay.ResultSnapshotRecoveryTests.test_recovery_does_not_change_racecard_snapshot_failure stable.test_result_coverage_replay.ResultCoverageReplayTests.test_pr1_four_real_fixtures_remain_complete_in_new_report
```

上面为 runner 与 label 的简写；执行时用第一段的绝对 Python/runner 路径。工具检查覆盖 `scripts/tests/test_test_impact.py` 的 28 项；可在工作树运行 `python -m unittest discover -s scripts/tests -p test_test_impact.py`。

## 原始文件摘要

全部位于 `/Users/mentianlu/.codex/runtime/result-coverage-pr2-20261130/`。`entry-receipts.json` 从最终日志逐行提取 PR2 收据，没有把模拟场次改写成目标历史四场。可用 `shasum -a 256 -c SHA256SUMS` 核验。

| 文件 | SHA-256 |
| --- | --- |
| `run-pg-tests.py` | `31421e0b25ad716c2f2888e8f3713ac19e32aea370aa7dc59f433ed29b3dccaa` |
| `red.log` | `1fbfeaa5629b31045ec14b65e37796dfbf51129678474b179de7f55683c9672d` |
| `coverage-red.log` | `86f4e5578f6c3870a57489982cd3297aebadae945fd91aa9c26e4549130b9069` |
| `us-path-red.log` | `80ba8e2e2e7f2080800db32e1b22702c389e24d56006a42fb4ff2453052425f8` |
| `public-boundaries-red.log` | `35e05d6fdd33a55c8e9932913d1619d9bc35ae87d671b2391203502cc0ec5a73` |
| `final-scope-red.log` | `e3a20b698061681c5a64677b60c2a1afcaa67e3efb23da0a8baad3ad606cec7b` |
| `entry-final.log` | `7040445a5376e63ea82d353dc4e546c958458c6e33885a16689d15917e46ad97` |
| `regression.log` | `67c648f63729596c7b2322bdee2eedf93174ab39a6a690c64d96b6f3239441c9` |
| `regression-final.log` | `dfc67ac17818182616dd20622151e868408b56f29de3f86f6bec51e8ee17f290` |
| `impact-tools.log` | `f1b5e5829e64b0ac7256bc42a8d126378903bec4a308bf64dd21a7200e77fe97` |
| `entry-receipts.json` | `8c7f51fad2b6ee63827e957a28e9ada34ed877add04f987daa4231aa4a51dd02` |

RED 的具体真假边界、各场原件与模拟故障区分见 [测试记录](test_cases.md)。复核发现并修复 racecard 被共用 CAS 路径影响的范围问题；最终只对 result 生效。四场历史根因和生产恢复仍待对应原件，不在这份通过结果内。

## 交付状态

本地自查完成，等待 Dot 独立 review；没有自称独立验收通过。无推送、远端 PR、合并、部署、生产操作或 PR 3。代码候选 SHA 与包含本收据的最终 SHA 以阶段交付消息和 runtime `candidate.json` 为准，避免文档自引用提交哈希。
