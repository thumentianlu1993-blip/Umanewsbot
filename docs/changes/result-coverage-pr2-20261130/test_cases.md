# 本地验证与证据边界

隔离 PostgreSQL 16，UTF-8，Unix socket 位于 `/Users/mentianlu/.codex/runtime/result-coverage-pr2-20261130`，端口标识 56440，无 TCP 监听；专用用户 `pr2_test`、测试库 `test_pr2_results`。不读取生产库或调用真实网页；入口测试拒绝真实 HTTP，原件通过注入 fetcher 回放。测试时间固定，不采用运行机器的当前时间替代赛时。

## RED

原始日志均在上述 runtime 目录；完整 SHA 见 `validation.md`。历史 RED 保留失败原因，不把测试夹具错误计为产品失败：

| 日志 | 范围和结果 |
| --- | --- |
| `red.log` | 原快照入口出现 3 个预期 CAS 错误、1 个恢复次数断言失败；另 4 个 ProtectedError 是测试拆除 enrollment 的顺序错误，已修正。因直接导入测试类额外收集了 PR 1 的 15 项，不能算新增覆盖。 |
| `coverage-red.log` | 修正夹具后，在仅转发旧 coverage 报告的临时入口上跑 4 项；缺四层、T+15、恢复动作和关闭态合同，4 项均断言失败。该脚手架仅为新接口 RED，不声称基线原本已有此接口。 |
| `us-path-red.log` | 旧美国采集入口 3 项：路径未命中仍误报 not_published，终报锚点无法恢复，关闭态对照通过。1 failure、1 error。 |
| `public-boundaries-red.log` | 11 项中 1 项失败：把正式行马名改错仍判完整；已补正式行与原始 observation 的身份核对。 |
| `final-scope-red.log` | 2 项中 1 项失败：恢复开关意外影响 racecard 的共用 CAS 路径；已仅限 result。四场 PR 1 结果兼容对照通过。 |

可复跑入口以 `run-pg-tests.py` 加 Django test label 调用。历史 RED 使用当时未实现/部分实现版本；在最终候选上同名用例应为 GREEN，不能仅复跑最终代码伪称重现历史 RED。

## GREEN 与业务断言

新增模块 `stable.test_result_coverage_replay` 共 27 项，覆盖：

- 分母独立于 checkpoint/结果；policy 失效、检查点被删除仍保留缺口；canonical 重复、非公开地区、取消、未来场次、日期变化与 T+15/T+30 分开。
- 影子入口 SQL 拦截拒绝 INSERT/UPDATE/DELETE/DDL，fetcher 拒绝网络；影子与恢复开关独立，默认关闭返回 disabled。
- 去除 enrollment、控制和名单、清空时刻后，实际发现→登记→自然到期 claim→writer→公开门禁；9 条正式行，2 条退赛，一次 publication；再次重放不重复发布。
- 网络发现失败保留分母，等待原有重试时间；恢复后只登记一次。无完整终态可登记 provisional observation，但不能生成正式赛果或 publication。
- 真实 PostgreSQL 双线程：两个恢复 worker 只有一个取得登记租约；旧 snapshot worker 在新 worker 已发布后读取新代次，不能覆盖；无快照需第二次容量申请，最多一次恢复；预算拒绝、异场 scope、关闭态及 racecard 隔离均验证。
- 正式结果逐马匹配 revision、observation 身份；公开开关关闭单列入库未展示。Django Client 实际 GET 详情 HTML，九行按马号、马名、名次和退赛状态与 fixture/正式表核对。
- 美国路径未命中与明确未公布区分；有合成 TOBA 终报锚点时只走既有获准 DRF URL，赢家冲突拒绝，关闭开关保留旧 not_published。

| 原件/场次 | 验证层次 | 正式行 / 退赛 | 限制 |
| --- | --- | --- | --- |
| 日本杯 131 | 原件→正常 claim→新四层报告 | 18 / 0 | PR 1 留存原件，不是重新抓取 |
| Jimmy Durante 599 | 原件→漏登记恢复→正式表→详情 HTML | 9 / 2 | 删除本地控制/名单、缺时刻是明确合成故障 |
| Hollywood Derby 605 | 原件→正常 claim→新四层报告 | 9 / 1 | PR 1 留存原件 |
| Hollywood Turf Cup 603 | 原件→正常 claim→新四层报告 | 6 / 1 | PR 1 留存原件 |
| BEL 2026-11-21 Race 9 | `fetch_us_observation` 实际采集入口 | observation 10 行 | 目录缺赛名及 TOBA 场次/赢家/人数锚点是合成；5 次离线文档读取，不是 5 次网络调用 |
| 京都 130 | 共用快照 CAS 机制模拟 | 未做逐马恢复 | 缺当时失败与终报原件，不能证明此机制就是该场当前根因 |
| Golden Rod 587、Clark 593 | 美国路径机制模拟 | 未做逐马恢复 | 缺同场权威终报及当时目录响应；不能断定命中新增 TOBA 分支 |
| Seabiscuit 604 | 发现网络失败/恢复机制模拟 | 未做逐马恢复 | 缺该场当时失败原件，不能证明历史网络恢复与实际漏采状态 |

以上不等同生产恢复、远端 CI、部署或独立验收。最终完整命令、结果、原始日志 SHA 与结构化回执见 `validation.md`。
