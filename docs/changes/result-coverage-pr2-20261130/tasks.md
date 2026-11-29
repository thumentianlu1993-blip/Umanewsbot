# 任务

- [x] (operations) 固定 PR 1 依赖，创建隔离分支/工作树，确认无生产操作授权。
- [x] (integration) 阅读原方案及当前发现、快照、四层公开读取入口，界定真实原件缺口。
- [x] (application) 先写影子无写入、分母和 T+15/T+30 边界入口 RED。
- [x] (integration) 先写 CAS 复用/重申领、目录未命中与网络恢复入口 RED。
- [x] (application) 实现默认关闭四层对账及有界补接入入口。
- [x] (integration) 实现快照 CAS 恢复与有证据的已批准路径回退。
- [x] (integration) 验证幂等、并发、关闭态兼容、正式/公开逐马对照和各拒绝边界。
- [x] (operations) 整理日志 SHA、范围和限制，准备本地候选；不启动 PR 3。

- [ ] (operations) Dot 独立验收本地候选（阶段门，尚未放行）。
