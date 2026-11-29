# 任务

- [x] (operations) 固定 PR 1 依赖，创建隔离分支/工作树，确认无生产操作授权。
- [x] (integration) 阅读原方案及当前发现、快照、四层公开读取入口，界定真实原件缺口。
- [x] (application) 先写影子无写入、分母和 T+15/T+30 边界入口 RED。
- [x] (integration) 先写 CAS 复用/重申领、目录未命中与网络恢复入口 RED。
- [x] (application) 实现默认关闭四层对账及有界补接入入口。
- [x] (integration) 实现快照 CAS 恢复与有证据的已批准路径回退。
- [x] (integration) 验证幂等、并发、关闭态兼容、正式/公开逐马对照和各拒绝边界。
- [x] (operations) 整理日志 SHA、范围和限制，准备本地候选；不启动 PR 3。

- [x] (application) 复现周期入口缺失及 provisional/部分行分类问题，完成实际任务周期补接入。
- [x] (integration) 补四场当前权威原件、赞助名称精确绑定、历史缺项与合成故障标注。
- [x] (application) 验证周期预算、T+15/T+30、批量查询、检查点并发恢复及四场公开 HTML。
- [x] (operations) 完成返修回归及原始日志/原件摘要归档。
- [x] (integration) 处理第二轮骑师 finding：实际赛后字段优先、逐马来源及冲突、关闭态和重复回放。
- [x] (application) 处理第二轮周期 finding：数据错误隔离、部分成功预算、旧路径延续和系统错误上抛。
- [x] (integration) 核对四场全部 38 匹实际出赛马骑师，与正式表及 HTML 对照。
- [ ] (operations) Dot 复审第二轮返修候选（阶段门，尚未放行）。
