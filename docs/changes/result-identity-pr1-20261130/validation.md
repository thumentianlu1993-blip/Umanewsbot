# 本地候选验证收据

## Dot finding 返修候选（2026-11-30）

- 返修实现提交：`529c4bf634e55ecebdfe0ec8a3010ecfcddec5e8`；tree：`23bb14ca27386c64fe421c1bc6180464291cdf3f`。
- 该提交修复关闭态兼容性；首版候选 `f89468fadeef9f12648f6122ab9d66dc6c142abc` 已经 Dot 独立核对，并因该 finding 暂未放行。当前等待原 reviewer 复审。
- 最终实现/测试文件在回归结束后未改变；随后仅补本文及交付文档收据。
- 固定基线 `094750924e5c0cbd2004cc3d66c2f759de7d456a` 导出运行，关闭态 10 类输入 × 3 次与基线完整一致；开启态 30 次及开启后关闭 4 次通过。边界与命令见 [compatibility.md](compatibility.md)。
- 249 项 PostgreSQL 相关回归通过（含 19 项专用回放），零跳过。四场分别 18/9/9/6 条、退赛 0/2/1/1，幂等和同 claim 并发保持通过。首版 28 项工具契约结果仍保留，本次未改工具/范围配置，未重复运行。
- `git diff --check` 通过；没有推送、合并、部署或生产写入，PR 2 未开始。没有独立复审通过、远端 CI 或生产开关切换验收结论。

|文件|结果|SHA-256|
|---|---|---|
|`compat-baseline-final.log`|生产等价基线：1 项，10 类/30 次入口通过|`d511200ecc8d51630920de32aa5537bacf414b502d38b503311c953cdaa3391e`|
|`compat-red.log`|返修前关闭态合同：1 项真实 failure|`83e24a4c16e365004aee22487f43b995fd2786d6217a8b683d1c69c9a81563f2`|
|`compat-targeted-green.log`|19 项专用测试通过，0 skipped|`0201cbf15e7d76eaaccd95432d9aa2b873822d8bf45bbd694ad10cfaab280803`|
|`compat-regression.log`|249 项 PostgreSQL 回归通过，0 skipped，59.373s|`0a57cd5fb3e501464293313c521c184885e44ed2d61c55b3ea0fae201638a538`|

日志根目录同下。RED 日志中完整 `FLAG_OFF_RECEIPT` 与基线收据不同，GREEN 中相同；最初基线探针用空期望对象提取收据的失败不计入产品 RED。关闭态恢复旧 writer 对解析后人工注入号码分歧的接受行为，该例不冒充“所有负例无发布”；开启态拒绝，具体限制已写入 rollout。

## 首版候选历史收据

- 实现提交：`705d18f9b46089baef659ae8966292abc58a1c81`。
- 实现 tree：`92d12eb1e03e1beea1da36ddbe8defeea7b723fa`。
- 基线：`094750924e5c0cbd2004cc3d66c2f759de7d456a`；与生产 `071d920b` 完整 tree 相同。
- 验证环境：macOS / Python 3.12 / 独立 PostgreSQL 16.15；只使用本地临时 socket，无 TCP 监听。
- 实现提交后应用、测试、夹具及设置未变；随后的提交只补本阶段文档。
- 结果：246 项 PostgreSQL 回归零跳过通过，其中本轮专用回放 16 项；另外 28 项测试工具契约通过。
- `git diff --check` 通过；新增 hydration JSON 中未发现非空凭据类字段。此项为本机定向自检，不称为独立安全审查。
- 首版交付时为本地审阅候选；当时 Dot 独立 review、远端 CI、推送、合并、部署和生产验收均未完成，后续 finding 与返修以上节为准。

## 原始日志定位与摘要

日志根目录：`/Users/mentianlu/.codex/runtime/result-identity-pr1-20261130`。以下 SHA 绑定原始日志，摘要不代替原始输出。

|文件|结果|SHA-256|
|---|---|---|
|`red.log`|四场真实入口 RED：4 failures，均为 result_roster_incomplete|`da218bf3f34a42cb0e3ba8f1e74b0ea3788cec05e2d57102a1b947f6754a9f35`|
|`dedup-red.log`|同失败内容再次调用 writer，目标断言真实失败；该轮还含已修正的夹具断言问题，不作为整轮结果|`9a943dc7c50ad0e11a143759df433831677cc15680772dfc86176d2b1d408a78`|
|`status-red.log`|未知终态原被归为 result_incomplete，目标 RED 1 failure|`6831d64bfcc2b7a96bd35864c1ccdd0a8f453a5faec02fcfbb0b9c837b5aa4fe`|
|`pg-committed.log`|固定实现最终 PostgreSQL 回归：246 tests，OK，0 skipped，51.867s|`97989902dde0e9c811b7714ecec7739806786b6aa5a2d63f0bb23e0e0d9fb159`|
|`impact-tests.log`|测试范围工具契约：28 tests，OK|`f74f49d9d2803677b5bf31989f4dd64bc69a6b99bfdbda185a6c29c1ccb4faa9`|

执行命令与边界见 [test_cases.md](test_cases.md)；四份原件与裁剪方法见 [fixtures 说明](../../../server/stable/fixtures/result_identity_20261129/README.md)。

## 逐场回放

|赛事|全量|退赛马号|确认与幂等|
|---|---:|---|---|
|131 日本杯|18|无|确认；单版本/单 publication|
|599 Jimmy Durante|9|9、2|确认；退赛无名次；单版本|
|605 Hollywood Derby|9|6|确认；退赛无名次；单版本|
|603 Hollywood Turf Cup|6|1|确认；退赛无名次；单版本|

四场均保留原 runner 名称；别名/产地只用于映射，原 observation 与匹配证据并存。
