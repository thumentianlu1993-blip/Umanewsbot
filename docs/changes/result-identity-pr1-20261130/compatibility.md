# Dot 开关兼容性 finding 返修

## 范围与实测基线

Dot 对 `f89468fadeef9f12648f6122ab9d66dc6c142abc` 提出的 finding 属实：关闭开关仍改变 writer 拒绝原因、增加号码检查，且把 unknown 从等待变成故障。本轮统一纳入 `RACE_DATA_RESULT_IDENTITY_REPAIR_ENABLED`；关闭时恢复旧行为，没有保留无条件开启的新安全强化。

固定基线 `094750924e5c0cbd2004cc3d66c2f759de7d456a`（此前核验与生产 `071d920b` 完整 tree 一致）通过 `git archive` 导出到本机 runtime 的 `compat-baseline-09475092`。只复制新回放测试和本地夹具，应用源码不改；独立 PostgreSQL 数据库 `test_pr1_compat_baseline`、无 TCP 监听，全部 HTTP 请求拒绝。基线与候选使用同一 `run_multisource_claim`，实际经过解析、来源身份、claim、writer、诊断及 publication 路径。没有访问生产数据库或重跑生产任务。

基线收据固定在 `server/stable/fixtures/result_identity_20261129/flag-off-baseline.json`。在返修前候选上比较发生真实 RED；返修后逐字段匹配。覆盖 reason、diagnostic category/fault/needs_attention、attempts/category_attempts/repeated_content、checkpoint/tracking 故障计数与 next_poll、正式结果、confirmed、revision、publication 和本地 alert incident。

## 对照结果

下表轮询间隔均为连续第 1/2/3 次失败后相对固定测试时刻的分钟数，不代表生产轮询 SLA。`needs_attention` 是诊断提示，未触发外部消息；collector 入口自身的 alert incident 始终为零，本轮不验证 QQ/邮件送达。

|合成输入|基线及关闭态|开启态|正式 publication|
|---|---|---|---|
|名册数量不符（正常适配器判断）|`result_incomplete` / incomplete，2/2/2 分钟|相同|均 0；保留 provisional revision|
|数量不符（模拟适配器误报完整，触达 writer）|`result_roster_incomplete` / parser，15/60/60|`result_roster_count_mismatch` / parser，15/60/60|均 0|
|同号不同名|`result_roster_incomplete` / parser，15/60/60|`result_runner_identity_name_conflict` / identity，60/60/60|均 0|
|HTML 未识别终态|`result_incomplete` / incomplete，2/2/2|`result_runner_status_unresolved` / parser，15/60/60|均 0；保留 provisional revision|
|HTML 重复马号|`jra_roster_invalid` / parser，15/60/60|相同|均 0|
|名册来源 ID 重复|`result_roster_incomplete` / parser，15/60/60|`result_runner_identity_duplicate` / identity，60/60/60|均 0|
|名册马号改变|`result_incomplete` / incomplete，2/2/2|相同|均 0|
|名册马号重复|`result_incomplete` / incomplete，2/2/2|相同|均 0|
|解析后人为制造结果马号与来源 ID 不一致|旧 writer 接受，18 条确认；6 小时后再轮询|`result_runner_identity_number_conflict` / identity，60/60/60|旧基线/关闭各 1；开启 0|
|正常完整赛事|18 条确认，单版本幂等；6 小时后再轮询|相同|均 1|

parser 的第 1/2/3 次 `needs_attention` 为 false/false/true；identity 从第一次起为 true；incomplete 始终 false 且不累计 fault。关闭后的值与基线完全一致。

**不能把所有负例称为“基线也无发布”。** 解析后注入的号码分歧绕过了正常 parser 对马号及 external ID 的同源构造，暴露旧 writer 的边界；并非发现实际线上新坏数据。本轮按关闭态兼容合同保留旧行为，开关开启才增加号码检查。原始 HTML 重复马号仍由旧解析器拒绝。若今后要求关闭开关仍保留新增检查，应另行改变回退合同；本轮没有默默如此处理。

开启后关闭的独立入口测试先生成 identity 失败及语义门禁，再关闭连续执行 3 次：旧错误码恢复，语义门禁/详情不再留在新诊断中，parser 内容次数重新为 1/2/3，轮询 15/60/60 分钟、提示 false/false/true。已有累计故障总数保留为 2/3/4；不会删除既有失败历史，也不会让旧语义门禁跳过 writer。

## 命令与阶段边界

本机日志根：`/Users/mentianlu/.codex/runtime/result-identity-pr1-20261130`。

```sh
# 固定基线验证（同目录的 run.py 只指定导出的 server 路径和隔离 PG 配置）
/Users/mentianlu/Code/umanews/.venv/bin/python \
  /Users/mentianlu/.codex/runtime/result-identity-pr1-20261130/compat-baseline-09475092/run.py \
  stable.test_result_identity_replay.ResultIdentityFlagCompatibilityTests.test_flag_off_matches_production_equivalent_baseline

# 候选 RED / GREEN（同一入口；RED 在应用返修前执行）
/Users/mentianlu/Code/umanews/.venv/bin/python \
  /Users/mentianlu/.codex/runtime/result-identity-pr1-20261130/run-pg-tests.py \
  stable.test_result_identity_replay.ResultIdentityFlagCompatibilityTests
```

RED 时类中只有关闭态对照，1 项真实失败；GREEN 新增开启态与回退切换，共 3 项。专用模块合计 19 项，四场原件回放、退赛、幂等和 PostgreSQL 并发仍通过。相关七模块回归及日志 SHA 见 [验证收据](validation.md)。最初基线探针使用空期望对象提取收据所产生的失败不算产品 RED。

本轮未重新访问生产，生产事实沿用上一阶段带时间只读证据；未验证真实生产开关切换、自然恢复或外部告警。Dot 复审待进行；停在 PR 1 门，不推送、合并、部署、补录或开始 PR 2。
