# 回放与测试记录

## RED

在尚未修改应用源码的 main `09475092`（与生产 `071d920b` 完整 tree 相同）上运行：

```sh
DB_ENGINE=sqlite SQLITE_DB_PATH=:memory: /Users/mentianlu/Code/umanews/.venv/bin/python server/manage.py test stable.test_result_identity_replay --noinput -v 1
```

四场各自失败于真实 `run_multisource_claim` 返回 `result_roster_incomplete`，正式结果均未落表。最初 fixture 配置错误已先修正，只有之后的四个目标失败计为 RED。另有重复失败语义测试在修复前实际触发第二次 writer，命中 `same failed gate` 断言；对应原始日志在本机独立 runtime 保存。

## GREEN 与覆盖

|赛事|整场行数|完赛|退赛|逐马结果与重复回放|
|---|---:|---:|---:|---|
|131 日本杯|18|18|0|通过，单 revision/publication|
|599 Jimmy Durante|9|7|2|通过，退赛无名次|
|605 Hollywood Derby|9|8|1|通过，退赛无名次|
|603 Hollywood Turf Cup|6|5|1|通过，退赛无名次|

退赛分别为 599：9 号 Weho、2 号 Forewarn；605：6 号 Bourbon Dream；603：1 号 Nitti。不是从缺行推断退赛，真实 chart 与补源名单/状态先交叉核验。

首版专用测试 16 项：四场全量、static/dynamic JRA 完整表比对、错场、缺行、重复马号、来源 ID 与号码冲突、明确 GB/IRE 冲突、非法产地、姓名碰撞、未知非完赛状态、另一场不受影响、flag off/on、原名与映射证据、同输入/页脚时钟去重、内容/解析器/核准映射改变后的重试、等待/网络/权限/身份分类以及 PostgreSQL 双 worker 同 claim 单次发布。部分负面输入明确为合成变体，不作为真实生产观测。

最终测试在本机独立 PostgreSQL 16.15 上执行（唯一 runtime socket、专用 `pr1_test`、不监听 TCP）；数据库不含生产连接或数据。实际命令：

```sh
/Users/mentianlu/Code/umanews/.venv/bin/python \
  /Users/mentianlu/.codex/runtime/result-identity-pr1-20261130/run-pg-tests.py \
  stable.test_result_identity_replay stable.test_race_data_sync_results \
  stable.test_race_multisource_jra stable.test_race_collection_failures \
  stable.test_us_flat_results stable.test_race_multisource_postgres \
  stable.test_race_data_sync_result_admission
python3 -m unittest scripts.tests.test_test_impact
git diff --check
```

等价复现：用独立空 PostgreSQL 设置 `DB_ENGINE=postgres`、`POSTGRES_HOST=<专用socket>`、`POSTGRES_PORT`、`POSTGRES_USER`、`POSTGRES_DB=postgres`、`POSTGRES_SSLMODE=disable`，再用 `python server/manage.py test <上述七个label> --noinput`。禁止使用生产配置。SQLite 只作先期 RED/快速诊断；并发证明来自真实 PostgreSQL。

首版收据见 [validation.md](validation.md)。本次兼容性返修另增 3 项测试（10 类输入各开/关连续 3 次及开启后关闭 4 次，共 64 次 claim），专用测试合计 19 项；基线、RED/GREEN 和回退边界见 [compatibility.md](compatibility.md)。相关回归包括正常 JRA、美国旧赛果、分类退避、来源与阶段隔离、完整性、发布准入及 PostgreSQL 原有 claim/登记并发。新测试已登记 impact catalog；本地计划因共享配置/映射控制文件变化按既有规则判为 full，本阶段没有推送，因此没有触发远端全量 CI，也不声称完成正式交付 CI。

## 限制

- 美国 TOBA 目标使用已核最小 fixture 替代缓存缺失响应；未验证 TOBA 实时发现。
- 回放采用测试授权和身份锚点；未验证生产 registry、当前网页取数、真实 Celery 调度、生产配置切换及公网逐马展示。
- 仅对已形成语义结果的确定性名单门禁去重；无法解析成结果的原始网页仍走原分类重试。
- 新证据在下一次既有取证时恢复校验资格；不新增实时变更通知或提前扫描调度。
- 自检和隔离测试不等于 Dot 独立验收；PR 2/PR 3 未开始。
