# PR 1/2 上线前本地集成与两场缺口预演

本轮已完成本地候选和证据包，等待 Dot 独立审阅。没有推送、远端 PR、合并、生产访问、部署、配置修改、补录或主动触发原自动任务。人工门禁统一引用根 `AGENTS.md`。PR 3 保持独立离线候选，不进入首批上线。

## 基线与范围

- 合并目标：`main`。本轮 `git ls-remote --symref` 成功，远端 HEAD/main 均为 `094750924e5c0cbd2004cc3d66c2f759de7d456a`；没有绕过网络限制。
- 祖先链：上述 main → PR 1 `2f1da945a75f35381af87f4b382dad8830493ead` → PR 2 `2b2be1399b445e09832c1bf261fb22ad77f0d269` → PR 3 `71d890b599b49ea002eedc61943d980a47b24bed`。PR 1/2 已包含全部 main，不需要重复 cherry-pick。集成分支从该 main 创建独立 worktree 后指向 PR 2，保留全部阶段锚点。
- 三条候选分支未在远端 refs 出现，连接器按三个精确 SHA 查询均未找到。此证据不保证远端所有隐藏或悬空对象均不存在。
- 工作树：`/Users/mentianlu/.codex/worktrees/result-release-integration-20261130/umanews`；分支 `codex/result-release-integration-20261130`。原 PR 1/2/3 和用户主工作树未修改。
- 已部署版本：**当前未知**。本地 11 月 23 日发布记录为 `071d920b245c311d3d3cf8967e8ca10c2ee46bbf`，其 tree 与 main 相同；这不是 11 月 30 日实时运行证明。公网 healthz 只返回 `status: ok`。原发布证据位于 race-gaps 工作树 `docs/changes/race-collection-failures-20261123/release_evidence.md`。

## 本轮新增改动

PR 1/2 已独立验收，本轮未重做阶段开发。当前公开 Chilukki 原件通过实际 collector 重现 `us_result_roster_mismatch:takethemoneyhoney,tkethemoneyhoney`：DRF 表格赢家短写 `Tkethemoneyhoney`，同一 PDF 赢家栏和奖金栏写完整名 `Takethemoneyhoney`，奖金马号 #4；Equibase 独立终报亦确认 #4 第一名。

修复仅在恢复开关开启、CD / 2026-11-29 / R11、原件 SHA `6f05677b6a2f7baca7dda3f48c144afaaa438267c533de595154dcff1844a760` 完全一致时生效；再核验 PDF 内完整名/#4/第一名，以及补表节目号/名次。保留原短写、完整名、证据 SHA 和同场身份到正式行 provenance，不加入全局模糊匹配。字节、身份、马号或名次变化均不套用；关闭恢复开关保留旧拒绝行为。没有新开关、数据库迁移或新增 beat。

## 两场真实证据与结果

| 目标 | 当前原件核对 | 隔离正式表 / HTML | 特别核验 |
| --- | --- | --- | --- |
| `us-toba-2026-undated-391`，Del Mar 2026-11-29 R3 Cecil B. DeMille | Equibase chart、DRF chart，DMTC 同日页 | 7 / 7 行：6 完赛，#4 River In Paradise 退赛 | 全部马号、名次、退赛、实际骑师；#6 保留 DRF 原写 `BerriosHectorI`，不强行展开补表省略的中间首字母 |
| `us-toba-2026-undated-382`，Churchill Downs 同日 R11 Chilukki | Equibase chart、DRF chart | 10 / 10 行：8 完赛，#5 Miss Authentic、#8 Just Singing 退赛 | #3 Conceit 为 Junior Alvarado；报名表注入旧骑师仍不覆盖赛后值；#4 全名修复受上述证据约束 |

北京时间 15:46 公开 canonical 页面均没有赛果表；此页面信号不能证明正式数据库零条或生产失败原因。Equibase/DRF 原件取得于 15:46，Sporting Life 同场补表于 15:47。逐场期待值人工依据 Equibase 核对，不以被测解析器自己的输出作为唯一真值。完整原件与 HTTP 收据在 runtime `public/`，提交 fixture 的原件 SHA、裁剪 SHA、取得时刻见 `server/stable/fixtures/result_release_20261130/documents.json`。

TOBA 当前请求返回 403；回放使用 11 月 11 日留存的两条原赛程行，明确不是本轮成功抓取。未增加许可来源；Equibase 和 DMTC 只作审阅真值，不接入新的生产采集路径。回放采集链仍为 TOBA 目标、DRF 目录/chart、Sporting Life 补表。其当前生产准入状态尚未读取。

## 已验和未验

实际入口为 `discover_future_race_data_sync_task` → `select_due_race_data_sync_task` → `sync_race_event_provider_task`，前置通过 `fetch_us_observation` 的真实 collector 注入本地公开原件。验证包括默认关闭、影子只读、缺 checkpoint 恢复、重复 worker、同场身份保护、逐马实际页面、无关赛事保持空白以及局部事务回退。

另对两场分别模拟“无时刻、无名单、无登记”：有事先核验的权威身份时周期补接入、正常 worker 和 HTML 成功；无权威身份则 `strong_identity_required`，不登记、不写赛果或 publication。此身份的建立是测试前置，不是允许生产自动猜测或改绑定。

生产主键、owner/generation、失败 checkpoint、来源许可、名单与历史失败原件没有读取，测试 PK 900391/900382、控制状态及旧骑师是明确模拟。当前解析缺口不等于已确认生产根因；不能据此宣称生产恢复。未来补录需按 [预演清单](two-race-preview.json) 核对实际 before image。该清单是 review-only，不是可执行生产 manifest。

验证详情见 [测试收据](test_cases.md)，下一步和回退见 [发布审阅方案](rollout.md)。
