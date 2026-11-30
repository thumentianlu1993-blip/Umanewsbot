# 2026-11-29 赛果身份回放夹具

只用于离线回归，不构成生产取数/写入授权。

- `cases.json`：2026-11-30 00:05 北京只读观察的四场赛事身份、已编号名册及最近解析观察的预期结果；未复制后台配置、token、个人数据、整个生产对象或凭据。赛事 ID 用于关联报告。
- `documents.json`：键是实际请求 URL 的 SHA；每项记录原始响应字节 SHA、夹具 SHA 和裁剪方法。回放 fetcher 拒绝清单外所有请求。
- `provenance.json`：四份失败归档 SHA 已与取回字节核对；日本杯两份原件均短写。另取 JRA 静态正式赛果，18 号为全名，全场身份及名次独立比对。
- JRA HTML 保留完整赛事表；Sporting Life 保留原始 `__NEXT_DATA__`；DRF 索引仅保留三场原始链接行；三份 chart PDF 字节未改。表格/JSON 有效字段未改写。
- 美国失败归档未包含 TOBA 日历响应（原有缓存路径）；测试明确以 `cases.json` 已核目标替代 TOBA 解析结果，**不宣称本夹具验证 TOBA 实时发现**。DRF 目录选择、PDF 解析、Sporting Life 全名单/退赛交叉核对、单场适配器、身份绑定、正式 claim、writer 与 publication 均走真实入口。
- 测试创建独立授权 policy 和强身份锚点，不复制生产 registry。原件使用本次观察时点离线重放；不证明当前公网响应、生产准入、真实 Celery 调度或自然恢复。

权威比对入口：
[JRA 日本杯](https://jra.jp/datafile/seiseki/g1/jc/result/jc2026.html)、
[Del Mar 11 月 28 日](https://www.dmtc.com/racing/results/2026-11-28)、
[Del Mar 11 月 27 日](https://www.dmtc.com/racing/results/2026-11-27)。
生产来源实际采用 DRF chart 与 Sporting Life 终报交叉核对，不能把 Del Mar 公网核对称为采集器原始响应。

`flag-off-baseline.json` 是新增合成边界的入口收据，不是生产赛事原件：固定基线 `094750924e5c0cbd2004cc3d66c2f759de7d456a` 的 `server/` 经 `git archive` 导出，在独立 PostgreSQL 上加载本目录夹具后，分别构造 10 类输入、连续调用 3 次 `run_multisource_claim` 得到。候选关闭态须完整匹配该收据；其中 `row_number` 在解析后人为注入号码分歧，旧基线会接受并生成本地测试 publication，开启态必须拒绝。详见 `docs/changes/result-identity-pr1-20261130/compatibility.md`。
