# 集成测试与原始收据

证据根目录：`/Users/mentianlu/.codex/runtime/result-release-integration-20261130/`。测试只访问独立 UTF-8 PostgreSQL 16：Unix socket 为本目录，端口标识 56442，用户 integration_test，测试库 test_release_results，无 TCP 监听。HTTP guard 拒绝真实网络，公开资料在测试前单独只读取得。

## 结果口径

- `replay-red.log`：3 项中 1 error 是 Chilukki 实际采集入口不可用；`collector-red.json` 进一步证明具体名单短写不匹配。另 1 failure 是测试期望将 Mitzman 骑师自动展开；代码实际保留 DRF 原写，后按独立原件明确展示边界，未修改骑师算法。不能把后一项当产品修复 RED。
- `replay-green-first.log`：3 项通过。
- `replay-boundaries.log`：7 项中的唯一 error 为测试误写模型名 RaceResult，修正为 RaceEventResult；保留失败记录，不算产品 RED。
- `regression.log`：**508 项，119.712 秒，OK，零跳过**。包含 PR 1/2 的既有 501 项以及本轮当时 7 项，覆盖实际定时入口、兼容性、身份/失败语义、来源/准入、完整性、公开页面、租约/并发与美国链路。
- 补充无名单/时刻/登记测试最初 2 项被 strong_identity_required 拒绝：`replay-final.log` 与 `missing-registration-diagnostic.log`。确定缺少测试前置权威身份，不放宽产品校验；正例显式从同场原件取得权威身份，另加无身份拒绝反例。
- `replay-final-green.log`：**最终目标模块 10 项，2.505 秒，OK**；与 508 项批次重叠 7 项，不能加总为 518 个独立测试。合计覆盖 511 个不同测试；没有声称单次跑完 511 项。
- `tools-final.log`：28 项工具检查通过，0.116 秒。`git diff --check` 和 fixture 原件/裁剪 SHA 复核通过。

本轮不是远端 CI、全仓全量测试、真实模型测试或生产验收。PR 3 未纳入分支。没有子代理；待 Dot 独立审阅，不以自身测试当独立 review。

## 复跑命令

```sh
/Users/mentianlu/Code/umanews/.venv/bin/python \
  /Users/mentianlu/.codex/runtime/result-release-integration-20261130/run-pg-tests.py \
  stable.test_result_release_replay \
  stable.test_result_coverage_evidence stable.test_result_coverage_replay \
  stable.test_result_identity_replay stable.test_race_data_sync_results \
  stable.test_race_multisource_jra stable.test_race_collection_failures \
  stable.test_us_flat_results stable.test_race_multisource_postgres \
  stable.test_race_data_sync_result_admission stable.test_race_data_sync_providers \
  stable.test_race_data_sync_discovery stable.test_race_multisource_enrollment \
  stable.test_race_multisource_coverage stable.test_race_public_coverage \
  stable.test_race_coverage_queue stable.test_race_coverage_recovery \
  stable.test_race_data_sync_r0 stable.test_us_workflow stable.test_us_observation \
  stable.test_us_release stable.test_us_pre_race
```

最终模块复跑使用同一 runner、label `stable.test_result_release_replay`；工具为本工作树 `python -m unittest discover -s scripts/tests -p test_test_impact.py`。日志中的 NOW=2026-11-30T08:00Z 是测试固定时刻，原 HTTP 取得时刻见 fixture documents.json，不混作真实观察时间。

## 可核验产物

`entry-receipts.json` 从最终日志提取 10 条结构化记录，包括重复回放、缺登记回放和局部回退；不是 10 场赛事。最终两场分别 7/10 正式行和 HTML 行，#4 与 #5/#8 退赛，14 匹出赛马实际骑师逐行核对。Mitzman 骑师明确保留原写，不猜中间名。两次重放各维持单一 revision/publication，原报名行不改，无关控制赛事不写。事务回退恢复目标空赛果、空确认、空 publication 和原缺 checkpoint 状态；生产 before/after 恢复未测试。

`version-evidence.json` 记录远端引用、祖先链和已部署版本证据边界。`two-race-preview.json` 位于本文目录，仅审阅，不可执行。最终候选 SHA 与 tree、工作树状态和摘要索引在 runtime `candidate.json`；避免在自身提交文件中循环引用自身 SHA。

| 原始文件 | SHA-256 |
| --- | --- |
| `replay-red.log` | `02da933d05101abc729243df1abc1441b2186db3f3385e557a7c777fde79f7a8` |
| `collector-red.json` | `8b0d09d65bd93d7e3a3f5de7f95802a012ea96bedb63b1abb0394f458b5f5df6` |
| `replay-green-first.log` | `bb9a35f88e97cec26bc505c3a716eb70e181a56a114d33be646d9c426bb1a42f` |
| `replay-boundaries.log` | `4349c457bcc2c48b170e93f6e1105d6c92b62cf44fb76a27343cb27048145bab` |
| `regression.log` | `aa14733b5d6b298903bc7890f62c05555b5fe62698aabfc7f223eeefd8cb2952` |
| `replay-final.log` | `4afe289a302b6479ac87eae5c9ad997369e5d8867ba1d69e8fed1236ceee3fdd` |
| `missing-registration-diagnostic.log` | `2cb66e0f0bf295d31b6c443761a3c657c8ddf59e98bfb776e8d8b4ec33b488d4` |
| `replay-final-green.log` | `7763d03ece4a69a339650713e32898c08eb547b1dadeed3d5f1ed3d1d562ad78` |
| `tools-final.log` | `36a4c1374274738f6fd530e89dc53f6ed9009d09dd5db1f2726e2eef9d7c2606` |
| `entry-receipts.json` | `b8772b6222bc2da7895d5dbc7da1d1de0679890edf2567d1bb7312475e003216` |
| `version-evidence.json` | `1747a9a917964ec524f3fac82aeeb5ea404666dfc6b5210fb827f8ceac12007c` |
| `run-pg-tests.py` | `27495efed18e4aa82c809f1c12158ae5c95ce44af0ec73381d9b404dc62414d0` |
| `remote-refs.txt` | `d3799543fa23a70a736bbca2477a42a7eff2fdd5bbd7fc9a505182e19d0989ed` |
