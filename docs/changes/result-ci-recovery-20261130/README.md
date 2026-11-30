# 赛果发布前 CI 共因与提交后回退

## 当前边界

本轮以 PR #336 head `aa4f1e154e89e6d9fbf25b56e4034c5ded0b51e9` 为基线，在独立 `codex/result-ci-recovery-20261130` 工作树修订。PR 1/2 保留，PR 3 不在候选内。只修改测试与文档；页面探针的版本合同未改。人工门禁引用根 `AGENTS.md`。

2026-11-30 17:46 北京复核远端 main 仍为 `094750924e5c0cbd2004cc3d66c2f759de7d456a`。必需 `test-plan-gate`、strict/enforce-admins 保留；无 GitHub webhook，现有 PR 工作流为隔离测试。前序生产自动化只读收据仍适用，本轮不访问生产、修改配置、启动任务或改动两个监控。没有红色合并。

## 95 项根因分组

Linux CI 基线 run `46335555034` 执行 7793 项，候选 run `46385293014` 执行 7877 项；两者 95 个失败 ID 完全相同，新增 84 项通过。计数包含子用例失败 ID，不能视为 95 个独立业务缺陷。

| 分组 | 失败 ID 数 | 证据和处理 |
|---|---:|---|
| O03/C020 模板观察器 | 80 | 当前详情表已为九列（新增负磅），观察器 `_leaf_shape` 与 `_extract_body` 仍锁定八列及旧列位；真实模板最小正例在 `role_structure` 被拒。保持 fail closed，未把拒绝改为预期通过。 |
| 公开地区夹具 | 7 | CalendarFilter 4、马匹履历 2、旧页面导航 1：缺省地区在当前公开五区范围之外。按夹具已有赛事身份补 japan/united_states；分页、数量、跳转断言全部保留，不扩大公开范围。 |
| 迁移夹具 | 3 | P01 2：0088 不再是当前叶子，改验证唯一叶子包含 0088 祖先并继续完整迁移/旧写入合同。历史 calendar 1：在 0078 schema 错用当前模型写新增字段，改用 0078 historical apps。 |
| 生命周期旧假设 | 5 | 两个 PG 并发/CAS 和一个 full-cohort 测试仍期待 T+30 自动完赛；按已批准现合同改为 running/awaiting_winner，并增加未确认/无赛果断言。两个 legacy-disarm 失败显式使用历史决策夹具，真实写入和关闭校验不 mock；同组另一个来源拒绝用例也明确重建旧边。 |

原始分组及 trace：`/Users/mentianlu/.codex/runtime/result-ci-recovery-20261130/failure-clusters.json`。生命周期现合同见 `docs/decisions.md` 2026-11-15 条目：时间只驱动开赛，完赛需要准入来源证据。

### 尚未处理的 O03 合同范围

代表用例 `stable.test_public_probe_template_adapter.TemplateAdapterFirstRed.test_first_positive_independent_expected`，本机最小复现 `probe-red.log`，定位收据 `probe-root-cause.json`。不是 CI 缺依赖或数据库故障。

不能只挪列下标、删负磅列、替换为旧模板、减少矩阵或接受 unverified 来消红：受审包对可见内容、body digest、字段、展示单位及三份合同有版本约束。最小独立路径是维护新版本展示合同/字段与来源映射、当前九列适配器和独立 golden，保留旧版本拒绝/兼容边界，重跑完整正负及伪造内容矩阵。这会变更 O03 观察器接受的证据合同，需独立定范围和复审；本次赛果修复不代替其授权。未声称全部 CI 已通过。

## 本机验证

隔离 PostgreSQL 16、UTF-8、Python 3.12，本机 Unix socket，仅 `test_ci_recovery`。原始命令入口为运行目录 `run-pg-tests.py`；数据库不开放 TCP。

- `fixture-red.log`：13 项中的 8 failure / 2 error；`fixture-green.log`：13 项通过。
- `lifecycle-red.log`：19 项中 4 failure；`lifecycle-green.log`：19 项通过。
- `full-cohort-red.log`：补核全名单后的另一项真实 RED，期待 applied 实际 noop。
- `affected-green.log`：全部受影响模块及相邻生命周期回归 204 项通过（93.945 秒）。
- 同环境 Ubuntu 24.04 / Python 3.12 / PostgreSQL 16 的正式 CI 将通过原 PR 必需工作流复验；不修改工作流、选择范围、skip 或门禁。

## 两场提交后回退演练

本机运行目录中的 `rehearsal.py` / `test_postcommit.py` 是独立、默认禁用的审阅原型，未接管理命令/任务/生产镜像。只接受显式 591/600 与精确 manifest SHA；强制固定本机 socket、端口、test 数据库并拒绝外层事务。它不是可以直接在生产执行的补录工具。

重建既有脱敏 before image，执行实际 `claim_multisource_events` / `run_multisource_claim`；仅从已取得且逐个校验 SHA 的七份完整公开原件读取。现行 policy 全文件摘要绑定，复建仅含 US 路由；不联网。与生产差别：旧 racecard observation FK、race_series FK 未导入；固定本地时钟，没有生产共享预算/缓存历史，网络故障和 worker 冲突由本地注入。TOBA 原件为历史留存赛程，不证明当前可抓取。

两场一起提交后，关闭数据库连接，从新事务读取并验证：591 Chilukki 十行（八完赛、#5/#8 退赛，Conceit 为 Junior Alvarado），600 Cecil B. DeMille 七行（六完赛、#4 退赛），正式表及 HTML 逐马校验。然后在新事务回退，再关闭连接、重读完整目标图。

恢复前比对精确 after image 并锁定目标；新增修订及派生行在恢复旧投影指针后删除。完整 before/after/restored image 保存在追加的 OperationLog，采集 observation 和生命周期历史 transition 保留；历史 transition 不能再视为当前状态。业务字段恢复，以下并发代次不倒退：tracking claim_generation/lock_version、lifecycle claim_generation 递增，next_result_revision_no 保留已消费值；旧 claim 经真实校验返回 claim_cas_stale。

`postcommit-final-v2.log` 的 11 项测试通过：提交/新事务/回退/重读；其他 worker 发布；after-image 漂移；重复回退；无关赛事；真实 PostgreSQL 并发回退及行锁竞争；活动租约；旧 claim；manifest/policy/原件不符；默认关闭/拒绝生产连接；第二场失败时整对事务不部分提交。原始审计和哈希清单随本地证据包提供。

### 仍需独立复审与生产批准条件

原型删除的新增修订/派生数据有完整审计副本，但其回退策略尚未经独立审核。只验证了本机重建状态；正式执行前必须重新取得精确两场 before image，确认来源准入有效、没有新发布和活动 worker，绑定获准版本与 manifest，并明确共享缓存/预算、任务排空及维护窗口。未经这些条件，不可把本地通过当成生产执行许可。当前生产发布及两场写入均未执行。
