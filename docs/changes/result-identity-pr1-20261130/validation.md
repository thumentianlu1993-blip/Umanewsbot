# 本地候选验证收据

- 实现提交：`705d18f9b46089baef659ae8966292abc58a1c81`。
- 实现 tree：`92d12eb1e03e1beea1da36ddbe8defeea7b723fa`。
- 基线：`094750924e5c0cbd2004cc3d66c2f759de7d456a`；与生产 `071d920b` 完整 tree 相同。
- 验证环境：macOS / Python 3.12 / 独立 PostgreSQL 16.15；只使用本地临时 socket，无 TCP 监听。
- 实现提交后应用、测试、夹具及设置未变；随后的提交只补本阶段文档。
- 结果：246 项 PostgreSQL 回归零跳过通过，其中本轮专用回放 16 项；另外 28 项测试工具契约通过。
- `git diff --check` 通过；新增 hydration JSON 中未发现非空凭据类字段。此项为本机定向自检，不称为独立安全审查。
- 当前为本地审阅候选；Dot 独立 review、远端 CI、推送、合并、部署和生产验收均未完成。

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
