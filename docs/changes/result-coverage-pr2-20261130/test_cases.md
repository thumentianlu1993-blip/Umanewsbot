# 本地验证与证据边界

隔离 PostgreSQL 16，UTF-8，Unix socket 位于 `/Users/mentianlu/.codex/runtime/result-coverage-pr2-20261130`，端口标识 56440，无 TCP 监听；专用用户 `pr2_test`、测试库 `test_pr2_results`。不读取生产库或调用真实网页；入口测试拒绝真实 HTTP，原件通过注入 fetcher 回放。测试时间固定，不采用运行机器的当前时间替代赛时。

## 初版 RED（d1bd506 候选）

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

初版新增模块 `stable.test_result_coverage_replay` 共 27 项，覆盖如下；返修新增周期与四场当前原件验证见下一节：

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
| 京都 130 | 当前原件→CAS 注入→正常 worker→正式表→HTML | 11 / 1 | 返修补充；当时 CAS 日志仍缺 |
| Golden Rod 587、Clark 593 | 当前终报→目录漏项注入→周期登记→worker→正式表→HTML | 8 / 1、11 / 1 | 返修补充；当时目录响应仍缺，未使用合成 TOBA final anchor |
| Seabiscuit 604 | 当前终报→发现网络故障注入→周期登记→worker→正式表→HTML | 12 / 1 | 返修补充；当时网络失败原件仍缺 |

以上不等同生产恢复、远端 CI、部署或独立验收。最终完整命令、结果、原始日志 SHA 与结构化回执见 `validation.md`。


## 独立 review 返修 RED/GREEN

原始日志在 runtime 的 `review-r1/` 子目录。

- `periodic-red.log`：原候选上 5 项，关闭态通过；3 项因实际任务无 `result_coverage` 输出而报错，1 项暴露未确认部分行被误归为 `ingested_not_public`。已接周期入口、修正正式完整性。
- `real-events-red.log`：四场中京都通过；Golden Rod、Clark 在真实当前入口抛 `us_result_path_unresolved`，是赞助全称与赛程短名不匹配；Seabiscuit 的一次失败是测试 policy 场地别名未对应新事件，不算产品 RED。更早 `real-events-first.log` 含测试 policy 有效期错误，保留但不算产品缺陷。
- `entry-final.log`：返修 46 项通过；随后补一项实际恢复任务 T+14/T+15/T+25/T+30 网络次数和分流验证，`timing-final.log` 通过。当前 PR 2 共 47 项（41 周期/机制 + 6 真实原件及边界）。
- `regression.log`：17 个相关模块 434 项、零跳过；`timing-final.log` 的最后新增 1 项单独通过。另工具检查 28 项通过。

周期实际 task 入口验证了默认关闭零额外 SQL、影子无 SQL 写入/网络、T+15 前不尝试及 T+30 再查、来源 Retry-After 不被跨过、每轮预算/优先级轮转、无关事件 source_refs 不变、缺时刻 provisional 不登记、已登记缺检查点由普通 selector 正常领取。恢复 checkpoint 保留 tracking 的 not-before，不改变已存在故障退避；owner 漂移/活动 claim 不补。

PostgreSQL 双连接补点竞争验证仅创建一条 checkpoint，另一 worker 看到 already-exists；已有双 worker 登记和 snapshot CAS 用例继续通过。批量读取实测已登记 1 场与 3 场查询次数相同；26 场窗口只取一页，报告不会扫描全部历史逐场查库。查询数的实测值见结构化回执，不宣称已做生产规模性能压测。

四场当前原件与合成故障严格分开，URL/SHA、精确身份、脚手架及未验项见 [证据矩阵](evidence_matrix.md)。


## 第二轮独立 review 返修

最终 PR 2 专门测试 55 项，全部包含在 501 项相关 PostgreSQL GREEN 中。新增实际骑师逐马断言覆盖 38 匹真实出赛马，实际取值/来源冲突、姓名多解/缺值、关闭态和重放幂等；实际 task 异常注入覆盖影子、恢复、损坏 JSON、发现单场损坏、部分 checkpoint 成功、返回前部分成功报错、系统异常，以及旧路径继续且保留剩余预算。原始 RED、脚手架失败、完整命令和摘要见 [第二轮收据](validation_r2.md)。
