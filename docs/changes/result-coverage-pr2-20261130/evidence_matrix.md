# 四场证据矩阵（返修）

本次公开资料取得于北京时间 **2026-11-30 02:56～02:59**。这是当前同场原件，不能倒推 11 月 28～29 日失败时已经可获取。未访问生产。原始响应和获取收据保留在 `/Users/mentianlu/.codex/runtime/result-coverage-pr2-20261130/review-r1/evidence/`；提交的最小 fixture 在 `server/stable/fixtures/result_coverage_20261130/`，`documents.json` 分别记录原件 SHA、fixture SHA、取得时刻及裁剪方法。

## 同场身份、同步路径和逐马结果

| event | 精确身份 / 当地时间 | 当前权威依据 | 本地入口到正式表/公开 HTML | 历史故障证据 |
| --- | --- | --- | --- | --- |
| 130 | 京都 2026-11-28 Race 11，ラジオNIKKEI杯京都2歳ステークス；JRA `08202605071120261128` | [JRA 官方全表](https://www.jra.go.jp/datafile/seiseki/replay/2026/107.html)，10 完赛 + ネーロノワール 退赛 | 当前 JRA 原件→合成缺 result checkpoint→周期恢复→普通 selector/worker；抓取期间注入旧 worker CAS stale，新 worker 当前代次复用；正式与 HTML 均 **11 行/1 退赛** | 缺当时请求、CAS generation/租约日志；不能断言历史现场已重现 |
| 587 | Churchill Downs 2026-11-28 Race 10；`CD:2026-11-28:10`；G2 GOLDEN ROD S. | [Churchill Downs 官方赛后稿](https://www.churchilldowns.com/horses/news/churchill-downs-news-release-stars-of-tomorrow-ii-stake-recaps/)，[DRF chart](https://www1.drf.com/displayChart.do?filepath=/download/simulcastweekly/charts/2611/CD2026112810.pdf)，7 完赛 + Breezy 退赛 | TOBA 旧赛程短名→DRF 目录（合成移除该行）→Sporting Life 当前同场终报索引→DRF chart→完整 runner 表→周期登记→普通 worker；正式与 HTML 均 **8 行/1 退赛** | 缺当时 DRF/SL/TOBA 响应和 discovery 日志；当前名称不匹配可复现，不能证明当时目录漏项 |
| 593 | Churchill Downs 2026-11-27 Race 11；`CD:2026-11-27:11`；G2 CLARK S. | [DRF chart](https://www1.drf.com/displayChart.do?filepath=%2Fdownload%2Fsimulcastweekly%2Fcharts%2F2611%2FCD2026112711.pdf)，10 完赛 + Chunk Of Gold 退赛 | 同上，经当前 SL 终报索引定位既已批准 DRF 路径；正式与 HTML 均 **11 行/1 退赛** | 同上，缺当时失败响应；不把当前终报视为历史可用性证明 |
| 604 | Del Mar 2026-11-28 Race 9；`DMR:2026-11-28:9`；G2 SEABISCUIT H. | [Del Mar 官方当日清单/全表](https://www.dmtc.com/racing/results/2026-11-28)，[DRF chart](https://www1.drf.com/displayChart.do?filepath=/download/simulcastweekly/charts/2611/DMR2026112809.pdf)，11 完赛 + Timayyyy 退赛 | 当前 DRF/SL 原件；合成 discovery `snapshot_fetch_failed`→十分钟后周期补发现→普通 worker；正式与 HTML 均 **12 行/1 退赛** | 缺当时网络响应/失败栈；只证明注入网络失败后的本地恢复和去重 |

公开页面验证不是只查 HTTP 200：实际读取详情 HTML 的 tbody，以马号逐一对比马名、完赛名次及退赛状态；同时核对正式表和仅一次 publication。期望值见 `cases.json`，机读回执含全部参赛身份。美国马号取官方/DRF/SL 对照后的 program number，不把 DRF PP 当马号；来源产地尾缀保留在原件，按既有来源语义正规化。

## 当前确认的新分支

第二轮独立 review 补充：第一轮只核对马号、马名、名次和退赛，遗漏实际骑师字段。Golden Rod #6 Stand By Me 的 DRF 原行是 `StandbyMe ... PratF`，Churchill Downs 赛后稿对应 Flavien Prat；SL 同场记录仍为 Tyler Gaffalione。已确认原合并逻辑无条件取补表骑师。修复后为 Flavien Prat，来源记录同时保留 chart 原文及冲突旧值。这里是当前原件的字段根因，不扩写为当时发现失败的根因。

`cases.json` 的 `verified_actual_jockeys` 按原文独立核对四场全部实际出赛马：京都 10、Golden Rod 7、Clark 10、Seabiscuit 11，共 38 匹。日本依据 JRA 原表完整骑师字段；美国逐匹对照 DRF 赛后列，姓名展开再核同场 SL，Golden Rod 换骑师另有主办方文字佐证，Del Mar 官方全表提供交叉验证。没有把实现函数的返回值用作唯一真值。Clark 反向保护固定 #11 Original Sin 为 Luis Saez（chart 的 PP 10 不是节目号）、#5 Dragoon Guard 为 Mario Gutierrez（chart 为 `Gutierrez Mario`），避免只适配无空格缩写。

四场正式表及 HTML 已增加上述逐匹骑师断言。美国退赛行不生成“实际骑师”；JRA 原有取消行保留官方原表语义，不把其列出的报名骑师计入 38 匹实际骑乘验收。无 chart 骑师、同姓首字母多解及补表冲突另用明确合成数据测试：不可靠实际值为空，多解保留 chart 原文。完整逐马来源、冲突及重复回放回执见第二轮收据。

Golden Rod 与 Clark 当前 DRF/SL 使用含赞助商的正式全称，而 TOBA 留存赛程使用短名。原采集入口不认可这些名称：关闭恢复开关仍为旧 `not_published`；开启但未补映射时 `us_result_path_unresolved`。返修仅按 **赛场 + 日期 + 级别 + 完整短名** 绑定两场已证实全称，不引入全局模糊匹配或任意去赞助词。日期、赛场、级别、赛名变化或重复 chart 均拒绝；chart 内部身份、名单和退赛门禁继续运行。

TOBA 本次真实请求返回 **403**，没有绕过限制。离线回放复用 11 月 11 日既有赛程原件中三条原始行，仅提供名称/日期/场地；未添加赢家、场次或人数，不把它称为最终权威结果。本次四场真实回放没有走合成 TOBA final-anchor 分支；该分支仍由独立 BEL 合成样例验证。

## 原件摘要

下列文件名相对于上述 runtime `evidence/`，均有同名 `.json` 获取收据。完整请求 URL 与状态在收据中；fixture 转换 SHA 在 `documents.json`。

| 原件 | 文件 | SHA-256 |
| --- | --- | --- |
| 京都 JRA HTML | `7a4e919c49ecb1cd.html` | `bf834855565ef15e8e05e3e587607b9b3045b28c2713f39a4f26eb678950417c` |
| Golden Rod 官方赛后稿 | `18969c34dd6b7156.html` | `7e63dbf412093ce443613729934efebb6dcfd661bb532a542f512dd58793fc69` |
| Golden Rod DRF PDF | `e553a36b2c1b9f9d.pdf` | `d3e189bfd8b5f307e9b36ed878e5a44833292552763a8a9b737cda5616f44a33` |
| Clark DRF PDF | `f532064ce02f3d93.pdf` | `4ede768b93c61d899589ffc452a07a79041bb6c7d0c650f5c843f0e5bc4477eb` |
| Del Mar 官方全表 | `f2896a76c0a7e275.html` | `ec9d061b3968a3c5979db8cc3336098213956fac24081079c31526720ad4aa1c` |
| Seabiscuit DRF PDF | `b2f1eb4fd517cc18.pdf` | `fa3311ff0bd5df270666b3318365c3e4c2295e2d96ed74ecbfbbbd6296651ed3` |
| 当前 DRF 目录 | `b16c8c258c4c5ce3.html` | `69bb0b24af67cd194083c2f64d098c84487464d26bfb9a5bbfe1ac26240457f7` |

## 脚手架及未验边界

测试 policy 是本地构造的许可白名单，沿用既有来源主机/路径；不是当前生产 policy 的证明。首次 attach 用当前解析结果建立本地 identity key，再删除本地登记模拟漏登记；京都本地 runner 名单由此次官方全表构造，不冒充历史出马表。CAS、目录漏行、缺 checkpoint 和网络失败均明确为合成故障。没有向外部发送生产样本。

JRA HTML 与 PDF 原字节不变；DRF 目录保留三条原始 link 行；SL 保留未改写的 `__NEXT_DATA__`，移除无关页面结构。这样验证业务解析与写入，不验证完整网页的线上传输、大小预算、风控和当前生产来源许可。历史 source-set/租约、当时队列状态与失败原件、生产正式行和公开页均未验证；本地通过不代表线上四场已恢复。
