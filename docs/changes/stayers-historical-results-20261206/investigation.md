# UmaFans 长途锦标及历史赛果排查与修复方案

2026 年 12 月 6 日北京时间。生产库、公开详情页和线上版本的本地回放共同确认了 **21 场**已举行但赛果缺失、名次错误或公开展示受限的赛事。长途锦标占 1 场，更早的赛事占 20 场。优先恢复长途锦标、日本杯和荷里活草地杯，三场都有可核验的完整官方赛果。[逐场清单、网站现状和验收值](affected_races.csv)

## 排查范围

以长途锦标开赛时刻 2026 年 12 月 5 日 15:45 日本时间、14:45 北京时间为截止点。按生产网页实际公开的日本、香港、美国、英国、法国五个地区，取已发布的独立赛事，剔除已合并的重复记录和分组赛事的汇总父记录。符合条件的赛事 **9,888 场**，其中 1,454 场为 2026 年。12 月 5 日计入已知更早开跑的鸣尾纪念和长途锦标。同日欧美晚场、无日期的停办记录以及后台其他地区不在这个公开赛事分母中。

先在生产数据库用只读事务查赛事状态、确认行、冠军和官方名次，再用线上网页的实际读取函数检查 343 场有实时或同步版本控制的赛事，336 场允许读取、7 场被拦截。最后访问 21 个异常详情页及鸣尾纪念对照页，逐页核对状态文案和赛果表行数。生产库主盘点始于北京时间 01:32，网页核对在 01:33 至 01:37 完成。

| 已核实的表现 | 场数 | 核对结果 |
|---|---:|---|
| 已举行，数据库仍是 `scheduled` | 11 | 公开页均显示“赛期已过，资料待补”，正式赛果均为 0 行 |
| 已记录完赛，赛果明细没有写入 | 2 | 日本杯、荷里活草地杯已有官方结果观察，网页“已完赛”，赛果表 0 行 |
| 已有部分名次，关键完赛马漏行 | 3 | 两场美国赛事分别漏掉亚军和冠军，一场香港赛事漏掉两匹并列亚军 |
| 已发布正式版本，网页读取受限 | 4 | 三场法国赛事及英国威望锦标共有 34 条确认赛果，网页均为 0 行 |
| 暂定记录尚未形成可公开的正式版本 | 1 | 英国夏活锦标有 7 条暂定记录、0 条确认赛果，网页为 0 行 |

只检查“已完赛、有冠军、有确认行”会把 9,870 场直接判为正常。上述四场受限赛事、纽约锦标和香港百周年纪念短途杯都落在这组里。全库筛查还发现 4,128 场的参赛名册行数大于已有赛果行数，其中 504 场为 2026 年。退赛、未出赛和未完成可以形成合法差额，因此本轮用官方名次断档、明确完赛马缺行、来源马名混入父名等信号定位，再逐场核实。21 是已证实数，尚未对全部 9,888 场逐马与外部成绩表对账。

三条英国取消记录另行核过。Jane Seymour 的 Sandown 原场次取消，次日 Warwick 另有已完赛记录 19599、8 条确认赛果。Hampton 的 Warwick 原场次取消，Windsor 另有记录 19598、6 条确认赛果。Aintree 的 Old Roan 原场次也按取消保留。[BHA 关于 Jane Seymour 改场的公告](https://www.britishhorseracing.com/press_releases/bha-confirms-all-chase-card-at-sandown-on-friday-jane-seymour-rescheduled-to-warwick-on-saturday/)

## 长途锦标为何漏采

JRA 正式结果为中山第 11 场、草地 3,600 米，15 匹全部完赛。9 号ローシャムパーク以 3:43.2 获胜。UmaFans 赛事 133 的精确开赛时间为空，正式参赛马、赛果、已审来源身份、采集登记、跟踪记录、赛果版本和发布记录均为零。[UmaFans 长途锦标](https://umafans.run/races/2026/jra-2026-1205-01/) · [JRA 出马表](https://www.jra.go.jp/JRADB/accessD.html?CNAME=pw01dde0106202605011120261205%2F80) · [JRA 正式赛果](https://www.jra.go.jp/JRADB/accessS.html?CNAME=pw01sde0106202605011120261205%2F3C)

1. **赛前卡被拒。** 站内赛历和已审系列名用 `ステイヤーズS`，正式卡头是 `スポーツニッポン賞ステイヤーズステークス`。生产版 `normalize_jra_race_name` 归一后仍保留冠名前缀。用生产别名回放正式卡，`parse_jra_card` 报 `jra_pre_race_identity_mismatch`，外层把候选拒绝合并成 `jra_race_identity_no_match`。数据库在 12 月 5 日 09:50 北京时间留下相同的外层失败码。
2. **赛后也缺少能绑定本届的证据。** 动态结果和 JRA 年度目录的静态结果都解析出同一官方场次键 `06202605011120261205`。结果携带的两个官方写法均与站内唯一已审系列名不相等，生产也没有该场次键或已验证出马表供登记复用。覆盖巡检记为 `not_scheduled / time_unknown`。[JRA 年度赛果目录](https://www.jra.go.jp/datafile/seiseki/replay/2026/jyusyo.html) · [本场静态结果](https://www.jra.go.jp/datafile/seiseki/replay/2026/109.html)
3. **单变量回放证实名称障碍。** 只在本地输入中加入正式冠名，原代码即能读出 15 匹编号马与开赛时间。出马表自身链接的结果页有同一场次键，15 组“马号、马名”与官方完赛表完全相同。正式绑定仍要经现有来源身份、届次和权限校验，单加展示别名只解决赛前读卡。
4. **最新网络错误是另一层故障。** 12 月 5 日傍晚留有快照提交时版本变化的记录，23:40 最近一次发现是 `snapshot_fetch_failed`，该次没有留存响应，下次计划为 12 月 6 日 05:40。赛前原件也已不在留存目录，无法还原各次失败的先后因果。可稳定复现的是上述身份障碍。同日鸣尾纪念 134 已在 12 月 5 日 14:47:30 北京时间确认并公开 18 条赛果，虽也留下过 `snapshot_lease_busy`，仍有正式版本 2029 和发布记录。[UmaFans 鸣尾纪念](https://umafans.run/races/2026/jra-2026-1205-02/)

## 更早比赛的故障环节

### 日本三场在登记前失去身份

东京体育杯 129 的站内系列名为 `東スポ杯2歳S`，官方为 `東京スポーツ杯2歳ステークス`。京都2岁锦标 130 的官方全名带 `ラジオNIKKEI杯`。浦和记念 204 归一后的正式名称仍带 `[指定交流]`。三场线上最近结果发现均为 `strong_identity_required`，均无正式采集登记。生产版分别解析出 12、11、9 条官方结果，但现有已审系列名称均匹配失败。京都的 11 条含 1 匹退出。浦和网页的 68 条来自报名预览，最终只有 9 匹。[JRA 东京体育杯](https://www.jra.go.jp/datafile/seiseki/replay/2026/106.html) · [JRA 京都2岁锦标](https://www.jra.go.jp/datafile/seiseki/replay/2026/107.html) · [NAR 浦和记念](https://www.keiba.go.jp/KeibaWeb/TodayRaceInfo/RaceMarkTable?k_babaCode=18&k_raceDate=2026%2F11%2F25&k_raceNo=11)

### 日本杯和荷里活草地杯已有官方结果，写入链没有走完

**日本杯 131。** 有 18 匹正式参赛马、8 次官方赛果观察。冠军观察触发了 `data_sync_winner_observed`，所以网页正确显示“已完赛”，而正式明细和当前赛果版本均为空。旧的逐马关联会拒绝 18 号的 `エシカルダイヤモン` 与 `エシカルダイヤモンド`。本轮用线上已有规则回放生产观察 6172，关闭规则能匹配 17/18，开启后 18/18。当前检查点连续 28 次报 `jra_header_invalid`。按 SHA 取回的失败原件标题是东京第 12 场的“出馬表”，没有 `.race_header`。JRA 年度目录指向的本届 G1 正式静态页则能被同一解析器读成正确场次键和 18 条正式结果。修复应在当前入口返回错页时用已核准的同场结果入口，再由已有写入逻辑处理。[UmaFans 日本杯](https://umafans.run/races/2026/jra-2026-1129-01/) · [JRA 日本杯正式赛果](https://www.jra.go.jp/datafile/seiseki/g1/jc/result/jc2026.html)

**荷里活草地杯 603。** 有 6 匹正式参赛马、266 次官方赛果观察，冠军观察同样触发完赛。历史检查点连续 24 次报 `result_roster_incomplete`。4 号 Gold Phoenix、5 号 Mondego 和 1 号 Nitti 的赛前名册带产地后缀。对生产观察 6712 回放，关闭已有匹配规则只能关联 3/6，开启后 6/6。结果为 5 匹完赛、1 号退出。检查点已无下次轮询，覆盖巡检为 `outside_recovery_window`。适合用这场已核实的输入走一次限定历史重放。[UmaFans 荷里活草地杯](https://umafans.run/races/2026/us-toba-2026-undated-394/) · [Del Mar 正式赛果](https://www.dmtc.com/racing/results/2026-11-27)

### 美国七场在选取赛果入口或获取快照时停下

对照生产实际使用的 TOBA 赛历摘要与 604 留存的 DRF 目录，后者有 1,896 项。用线上代码分别关闭、开启结果路径恢复规则离线回放。604 的目录是七场可交叉核对的同期证据，各场首次失败的原始响应留存情况不同。

| 赛事 | 发现与回放 | 处理方式 |
|---|---|---|
| 斗士锦标 570、赛马会橡树大赛 572、赛马会打吡 573 | 均记录 `not_published`。目录实际有赛果，分别使用赞助全名、去掉 Invitational 的短名。开、关现有恢复规则都无法选中，备用日表也返回路径未解出。官方最终场号依次为 Belmont R10、R7、R6 | 用同日同场地的最终赛果核准三个标题、场号和级别，绑定后与独立名单核对。保留与赛前顺序不同的最终场号。[NYRA R10](https://www.nyra.com/belmont/racing/results/?day=2026-11-28&limit=results&race=10) · [NYRA R7](https://www.nyra.com/belmont/racing/results/?day=2026-11-28&limit=results&race=7) · [NYRA R6](https://www.nyra.com/belmont/racing/results/?day=2026-11-28&limit=results&race=6) |
| 金枝锦标 587、Clark 593 | 旧规则均返回 `not_published`。线上现有恢复规则已能在目录和独立日表中分别选中 Churchill Downs R10、R11。两场留下的失败都早于开关启用，593 已过窗口 | 复用已有规则。587 可先核对自然重试，593 走限定历史恢复。验收分别为 7 匹完赛加 1 匹退出、10 匹完赛加 1 匹退出。[Churchill Downs 金枝锦标](https://www.churchilldowns.com/horses/news/churchill-downs-news-release-stars-of-tomorrow-ii-stake-recaps/) · [Clark 单场成绩](https://www1.drf.com/displayChart.do?filepath=%2Fdownload%2Fsimulcastweekly%2Fcharts%2F2611%2FCD2026112711.pdf) |
| 海饼干锦标 604 | 两种模式都能在自己的留存原件中选中 Del Mar R9。最近一次故障为 `snapshot_publish_cas_stale`，只有版本过时的证据，具体竞争者未能还原 | 重读当前版本、遵守快照租约及退避，届次一致后只提交一次。验收 11 匹完赛加 1 匹退出。[Del Mar 正式赛果](https://www.dmtc.com/racing/results/2026-11-28) |
| Colonial Cup 20926 | 11 月 30 日在 NSA 条件册获取步骤报 HTTP 502，未登记并已过窗口。NSA 证明 11 月 22 日 Camden **第 5 场**已举行，条件册编号 **138**。留存 DRF 目录也有 CAM R5。冠军 Western Fold，9 匹全部完赛，网站现有 9 条为赛前预览 | 核对 NSA 最终成绩、编号卡与同场独立 chart，再走历史登记。原 502 的上游原因未知。[NSA 正式成绩](https://nationalsteeplechase.com/wp-content/uploads/2026/11/Colonial-Cup-Results.pdf) · [Camden R5 单场成绩](https://www1.drf.com/displayChart.do?filepath=/download/simulcastweekly/charts/2611/CAM2026112205.pdf) |

### 两场漏掉前二，一场并列第二被记成退出

纽约锦标 370 缺少 6 号 Cankoura 的第 2 名，贝蒙橡树大赛 401 缺少 3 号 Kensington Lane 的冠军。两场从历史导入的候选结果起就已经少行。用原来源 HRN 的比赛日页面回放，马名没有链接时解析器读入整格文本，把父名 Persian King 或 Starspangledbanner 接到马名后面。后续按纯马名查找，找不到即跳过，分别产出 7 条（第 1、3 至 8 名）和 9 条（第 2 至 10 名），与生产逐行一致。两场应分别纠正马名字段并补回正式名次。[NYRA 纽约锦标](https://www.nyra.com/saratoga/news/portfolio-duration-shows-heart-in-g1-new-york-victory/) · [NYRA 贝蒙橡树大赛](https://www.nyra.com/saratoga/news/kensington-lane-strolls-home-a-winner-in-g1-belmont-oaks/)

2018 年香港百周年纪念短途杯 2094，官方 8 匹全部完赛，1 号 MR STUNNING 与 8 号 BEAT THE CLOCK 均为 `2 DH`。生产历史名册把这两匹都标为退出，已应用的历史赛果候选 5130 从生成时就只有 6 条。库里余下六匹的官方名次是 1、4 至 8。已锁定错误发生在候选准备阶段，未找到生成该批候选的原始脚本版本。修复时同时校正两匹参赛马的状态与官方名次，区分显示名次与存储排序。[香港赛马会正式赛果](https://racing.hkjc.com/en-us/local/information/archive/localresults?RaceNo=7&Racecourse=ST&racedate=2018%2F01%2F28)

### 法国三场、英国两场的公开读取条件

法国莫特尔锦标 755、昆西大赛 756、多维尔大赛 757 各有正式版本 18、15、16，分别保存了 11、6、7 条确认赛果。调用当前网页读取函数，三场均因登记策略摘要变化返回 `data_sync_enrollment_policy_drift`。英国威望锦标 956 的正式版本 17 有 10 条，返回 `data_sync_source_identity_expired`。这四场的正式版本都有发布记录，网页现在都显示“赛果待确认”、0 行。需要先确认历史公开展示的授权条件，合格的可恢复原版本读取，无须再次采集。[France Galop 多维尔大赛赛后公告](https://www.france-galop.com/fr/content/le-veteran-al-aasy-remporte-le-lucien-barriere-grand-prix-de-deauville) · [威望锦标成绩](https://www.racingpost.com/results/21/goodwood/2026-08-30/925757/)

英国夏活锦标 924 的当前版本 2 仍为暂定，7 行全未确认。已有一份 `bha_manual` 正式观察，但此前人工来源不授予自动化权限，今日公开读取返回 `policy_automation_not_allowed`。应复核正式观察与每匹终态，在有效权限下完成正式审定和发布。仅放开网页读取会把暂定行误作正式结果。[冠军马主记录](https://www.godolphin.com/runners-and-results/racecard/923172)

## 修复顺序与验收

| 顺序 | 实施范围 | 测试和验收 |
|---|---|---|
| 1. 恢复三个证据齐全的实例 | 133 将本届已核准的 JRA 官方冠名、场次键和编号卡绑定到正确赛事。131 用经过校验的年度目录切换到本届正式结果页。603 用已核准结果和现有同号产地规则做限定重放。确认来源有效、当前写入归属和人工锁后，用现有正式写入与发布路径处理 | 从与生产相同的初态起跑。133 从零登记恢复 15 条与正确赛时，131 从空版本恢复 18 条，603 展示 5 匹完赛和 1 匹退出。详情页、赛事列表、当前正式版本和数据库一致，二次提交零新增版本，134 对照赛保持 18 条 |
| 2. 修正日本和美国的赛果发现 | JRA/NAR 的别名按系列、届次和生效日期核准。优先核对官方编号卡或已批准场次键、日期、马场、场号及独立名册。美国补三个核准标题，现有规则可工作的 587/593 直接复用，604 处理快照版本冲突，20926 复核条件册、正式赛果与 R5 chart | 测试原始生产初态、同日同场地多场、不同届同名赛事、场次键冲突、同分组不同场、缺末行及报名预览。任一冲突停止写入。将候选具体失败码、请求类型和场次键留给日后诊断 |
| 3. 修复历史导入的逐马结果 | HRN 按马名单元的结构分开马名与父名，用马号及正式 chart 二次核对。HKJC 接纳数值名次带平头标记，保留官方并列名次和出赛状态。遇到来源已列完赛而无法关联的马，应产生明确的部分结果状态 | 370 必须恢复亚军，401 必须恢复冠军和第 1 至 10 名，2094 必须恢复 8 匹和名次序列 1、2、2、4、5、6、7、8。用真正退出、未完成和同名有歧义的样例做反例 |
| 4. 解决历史赛果的展示权 | 四个正式版本逐一检查原发布凭证、历史展示许可和撤回记录。许可覆盖历史展示时，读取已发布版本并保留审计。权限不足时采用有历史展示授权的来源重新审定。924 另走正式人工审定 | 四个已有版本分别显示 11、6、7、10 条。924 必须取得有效的正式版本。过期且无历史权利、已撤回来源、仅有暂定结果的测试均应保持受限 |

实施前用脱敏官方原件在本地测试库固定上述失败。历史恢复清单按场绑定事件 ID、官方场次键、来源文件 SHA、现有版本、逐马终态和预期差异。每场先生成只读差异，再按原写入归属处理。并发时重新比较预期版本，发生变化的一场留待复核。记录变更前的关联、状态、名册、结果、版本和发布指针，使回滚能恢复这场的原投影。发布或生产写入的授权范围引用仓库根 `AGENTS.md`。

后续覆盖检查同时记录已知开赛时间、已确认完赛、正式明细完整度、网页可读性四项。日期已过去但时间未知的实例也要有可定位的待办。把“冠军已知、明细为空”和“历史正式版本已发布、当前读取受限”列为两种不同的告警理由，便于按故障环节恢复。若需改变公开状态文案，可分别表达完赛事实与完整赛果可用性。

### 现有实现入口

| 流程 | 线上版本中的代码位置 |
|---|---|
| 日本赛前、赛后身份与选页 | `server/stable/services/race_pre_race.py` 的 `parse_jra_card`、`discover_jra_pre_race`。同目录的 `jra_annual_result` 位于 `japan_source_discovery.py`，`resolve_observation` 位于 `race_source_identity.py`，`fetch_bound_observation` 位于 `race_data_source_adapters.py` |
| 逐马匹配与美国成绩表 | 同目录 `result_runner_identity.py` 的 `reviewed_name_match`、`us_flat_collection.py` 的 `select_chart` 和 `chart_from_final_summary`、`us_prerelease_collection.py` 的 `collect_nsa` |
| 历史导入 | `server/stable/race_reference_parsers/horse_racing_nation.py` 的 `_horse_name`、`_parse_track_day`。香港历史样例应从候选 5130 的英文来源与正式场次重新构建 |
| 公开详情与巡检 | `server/stable/services/race_events.py` 的 `resolve_race_live_public_reads`，以及同目录 `race_data_sync_admission.py`、`race_data_sync_control.py`、`result_coverage.py`。网页文案位于 `server/stable/views.py` 的 `_public_race_status_label` |

## 证据位置与限制

- 采集与回放固定在线上同步服务提交 `654db1d8d33342377a777673c4575b26d49325e3`，网页固定在 `03a4dd7463b92665d1696e8b8222ab0e7e2a702d`。赛果身份修复、覆盖观察和恢复三个开关于 12 月 6 日 00:54 北京时间在同步工作进程生效。鸣尾纪念的成功早于这次开关启用。
- 本机证据目录为 `~/.codex/runtime/stayers-historical-audit-20261206/`。`inventory.json`、`structure.json`、`gates.json`、`public_pages.json` 和 `public_extra.json` 保存盘点与实际公开页读数。`replay_jra.json`、`replay_jra_static.json`、`replay_older.json`、`replay_writer.json`、`replay_legacy.json` 保存具体输入下的回放。生产数据库查询均在只读事务中执行。
- 核对 16 个不同失败原件的 SHA，仍可读取并逐字节验证的有 2 个，分别是 131 的错页和 604 的目录。其余 14 个在留存目录中不可用。对这些病例，报告区分了数据库记录的最后故障、今天可复现的机制和仍未知的当时原因。
- 01:34:47 在同步容器内读取失败原件时，内核因内存不足终止了本次排查启动的 Python 进程，退出码 137。余下原件转到本机解析。01:42 复核容器仍在运行、重启为 0，原 Celery 父子进程存活，事后已有 10 个采集检查点成功更新。同期复读 21 场及对照场，赛事状态与确认行数均和初读一致。本次排查没有执行赛事数据写入、重跑或部署。
