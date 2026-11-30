# 任务

- [x] (integration) 核对远端基线、生产只读状态、四份失败归档及 JRA 完整正式赛果。
- [x] (integration) 在真实 collector/claim/writer 入口复现四场相同 RED。
- [x] (application) 新增限定身份关联、细分失败与匹配证据，保留完整性和发布约束。
- [x] (integration) 复用 checkpoint 实现语义失败去重与变更后重试，加入独立开关。
- [x] (integration) 四场全量、退赛、幂等、拒绝边界、版本变动与故障分类回放。
- [x] (application) 独立 PostgreSQL 同 claim 并发回放验证单次发布。
- [x] (integration) Dot finding：先以生产等价基线固定关闭态 RED，再完成 10 类开关对照和开启后关闭的入口验证。
- [x] (application) 将新增号码检查、细分原因及 unknown 故障处理统一纳入独立开关，恢复旧错误码和重试/告警语义。
- [ ] (operations) 固定最终候选后由 Dot 独立验收；当前阶段不推送、不创建远端 PR。
- [ ] (operations) 后续交付按根 AGENTS.md；本阶段不开始 PR 2。
