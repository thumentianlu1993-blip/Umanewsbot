# 赛果修复与 O03 联合候选

## 集成范围

共同基线 main：094750924e5c0cbd2004cc3d66c2f759de7d456a。

- #336：ee3840ac2398b69962c76c9548b30e19498d7389，PR1/PR2 赛果修复和 15 项旧 fixture 修正。
- #337：adfff8cad4f878a2d0f170253f3c5d388ac1b19e，已独立复核通过的合成八列/九列观察合同。
- 联合代码锚点：c767f64c61024be00ffe9dcfb6ce2b1dc76fa191。独立工作树 ci-transport-integration-20261130；原两个工作树和工件均不修改。

合并冲突仅在测试 catalog/rules 尾部新增项；使用共同基线作三方 JSON 合并，保留两边全部测试、profile、路径和旧 allowed_skips。O03 实现/fixture/测试与 adfff8ca 逐字节相同，赛果实现与 ee3840ac 相同。CI workflow、测试 Dockerfile 和执行器均沿用基线，PR3 排除。

## CI 构建诊断

同仓 UTC 09:53 成功构建，与 UTC 12:58/13:03 失败使用相同 Ubuntu 镜像摘要、Dockerfile、runner 2.338.2 和 runner image 20261122.23.1；失败点是官方源 HTTP 连接，不是测试失败。成功 runner 在 westus3，失败分别在 northcentralus、eastus；不能仅从地区差异推导策略。

独立诊断 run 46431175596 在同一 runner 对照宿主和 Docker：两处对 archive/security 官方源 HTTP 都取得有效签名原件；archive HTTPS 通过，但 security HTTPS 两处均失败。无法证明固定的 HTTP 端口策略或 Docker 配置错误；上游/路由瞬时变化仍未细分。因此没有采用未经完整验证的 HTTPS 候选，也没有改镜像源、代理、访问策略或网络权限。

随后原配置、固定联合代码的 run 46431759268 完成镜像构建、工具链验证和全量目录收集，确认此次构建链恢复。该 run 是明确的 validation-only，不是业务交付绿门。未将临时诊断 workflow 或 CI HTTPS 候选纳入本变更。

## 验证与下一步

联合代码 c767f64c 的本地 PostgreSQL 511 项、双版本 O03 47 项、工具 73 项通过；PostgreSQL 使用新专用 socket/数据库，未动原测试库。原始命令、日志与哈希在 /Users/mentianlu/.codex/runtime/ci-transport-integration-20261130。

完整计划仍为 full、400 labels；只增加 O03 新覆盖，不删旧测试、不改 skip。将联合候选推进 #336 后必须等待正式 required test-plan-gate，按基线逐 ID 对比 95 项旧失败、新增测试、跳过与完整执行。本文落盘时该正式 CI 尚未完成；不能把本地或工具链绿色作为全量通过。

本轮没有合并 main、部署、生产配置/开关/任务/数据操作、外部通知或监控修改。生产发布包与两场限定补录须分别绑定最终版本、镜像、有效的生产 before image 与回退面，原有旧收据不能自动升格成执行授权。人工门禁统一按根 AGENTS.md。

回退锚点保留：PR336 ee3840ac、PR337 adfff8ca、共同基线09475092。首发和两场动作仍依原发布包边界；本次集成没有新增生产动作。
