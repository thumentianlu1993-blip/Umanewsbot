# 赛事日历来源注册表（九地区）

> 适用范围：2025 年起的赛事日历与赛果采集。比赛范围为国际分级赛 G1/G2/G3（含英爱法障碍 Grade 1-3、日本 J-G1~J-G3）+ 地方一级赛（日本 NAR Jpn1；中东仅 ICS 国际认可场次）。
> 配套历史目录来源（1984 起逐年细节）见 [historical_race_catalog_sources.md](historical_race_catalog_sources.md)。

## 总原则

1. **全集基准（ground truth）= IFHA《International Cataloguing Standards》蓝皮书**：每年 4 月发布当年版，整本 PDF 位于 `https://www.tjcis.com/pdf/icsc{两位年份}/{year}_EntireBook.pdf`，季后升降级/变更见 `PostPub{year}.pdf`。凡 ICS Part I 收录的 G1/G2/G3 即为国际认可分级赛全集；解析时以每个国家章节末尾的官方计数行（`Total Graded/Group races`、`Number of G1/G2/G3 races`）做自校验，不一致即失败，不得输出"空成功"。
2. **ICS 定集合与级别，官方赛历定日期/马场/冠名**：ICS 不含比赛日期；日期、马场、赞助冠名以各官方赛历为准。两边对不上的条目（ICS 有而官方赛历无 = 停办/改名；官方有而 ICS 无 = 本地分级或未获国际认可）必须进人工审核队列，不静默丢弃。
3. **变更追踪三层**：(a) 年内 ICS PostPub 附录；(b) 区域 Pattern Committee 公告（欧洲 Pattern Committee / Asian Pattern Committee / APC via ARF）——级别变更通常比下一年 ICS 早半年；(c) 官方赛历版本号/修订日期。
4. **赛果采集官方优先 + 第三方交叉**：每地区至少双源；官方源写 `approval_authority=official`，可信第三方写 `human_reviewed_reference`（见 decisions 2026-08-16 同等置信度口径）。
5. **年份口径**：跨年赛季地区（香港 9-7 月、澳洲 8-7 月、中东 11-4 月）一律按 `local_date` 实际公历年归属（主线 `derive_public_year`），赛季标签保存在 `season_label`/`source_refs`。
6. 所有抓取低频限速、请求预算、source cache + SHA-256；空结果 fail closed。

## 全局基准来源

| 来源 | URL | 用途 | 备注 |
|---|---|---|---|
| IFHA ICS 蓝皮书（当前版） | `https://www.tjcis.com/default.asp?content=ICS` / 整本 `https://www.tjcis.com/pdf/icsc26/2026_EntireBook.pdf` | 全球 G1/G2/G3 全集与级别认定 | 每年 4 月新版；解析器 `runtime/tools/prepare_tjcis_ics_catalog.py` |
| IFHA ICS 历年版 | `https://www.tjcis.com/default.asp?content=PASSYR` | 1998 起历年骨架 | 1998 之前不可用 |
| ICS PostPub 附录 | `https://www.tjcis.com/pdf/icsc{yy}/PostPub{year}.pdf` | 季后升降级/变更勘误 | 必须与同年正本一起使用 |
| The Racing API（TRA） | `https://www.theracingapi.com` | 临近赛事出马表/赛果同步（race_data_sync 登记体系） | 覆盖：英/爱/港完整，法/日/德/澳/阿联酋为 group 级，沙特极弱；合同 registry 有 `valid_until`，需定期续验 |

## 日本（区分 JRA 中央 / NAR 地方）

### JRA（中央）

| 用途 | 来源 | URL / 说明 |
|---|---|---|
| 年度全集/赛程 | JRA 官方重赏一览 | `https://www.jra.go.jp/datafile/seiseki/replay/{year}/jyusyo.html`（G1/G2/G3/J-G1~3） |
| 赛果（官方） | JRA 重赏 replay 结果页 | 上页逐赛事链接；既有 adapter `jra_detail` |
| 赛前出马表 | JRA 赛前页 → `RaceEventDataCandidate(source_name=jra_pre_race_v1)` | 只写候选；身份发现不能依赖 TRA（free 对日为空），见 `docs/reports/2026-09-20-all-comers-lifecycle-root-cause.md` |
| 交叉验证 | netkeiba | 既有 `netkeiba` provider |
| 赛历公布节奏 | 前一年 12 月公布全年重赏日程 | 12 月触发次年全国对账 |

### NAR（地方）

| 用途 | 来源 | URL / 说明 |
|---|---|---|
| 年度全集/赛程 | NAR 官方ダートグレード竞走列表 + 年度 PDF | `https://www.keiba.go.jp/dirtgraderace/{year}/racelist/index.html`（Jpn1 在范围内；Jpn2/Jpn3 存量保留、不主动扩） |
| 赛果（官方） | keiba.go.jp RaceMarkTable | 经 `racecard.html` 自动发现；既有 adapter `nar_detail` |
| 交叉验证 | JBIS | `jbis.or.jp` |
| 赛历公布节奏 | 前一年 11-12 月 | 同上 |

## 中国香港

| 用途 | 来源 | URL / 说明 |
|---|---|---|
| 年度全集/赛程 | HKJC 官方 G2/G3 页 + 赛事中心 + ICS 香港章节 | `https://racing.hkjc.com/zh-hk/international-racing/g2-g3-races/index`、`https://campaigns.hkjc.com/racing-event-hub/ch/` |
| 赛果（官方） | HKJC resultsall → localresults | 既有 adapter `hkjc_detail`；正式赛果可回溯至 1984 |
| 交叉验证 | ICS 香港章节 | 香港在 ICS 不同年代分布于 Part I/II，解析按分册页头切换 |
| 赛历公布节奏 | 赛季前 7-8 月（马季 9 月-次年 7 月） | **注意马季跨年错位**：2025 日历年 = 2024/25 赛季尾段 + 2025/26 赛季初段 |
| TRA 路线 | 完整覆盖，可用于临近登记 | 已在 standing policy |

## 英国

| 用途 | 来源 | URL / 说明 |
|---|---|---|
| 年度全集/赛程 | BHA 官方 Pattern/Listed 年册（Flat + Jump 两册分开解析） | `https://www.britishhorseracing.com/about/publications/pattern-and-listed-race-books/`；2026 Flat PDF 无文字层时需 OCR（2026-07 已验证可行） |
| 赛果 | Sporting Life racecards/results API + 结果页 | 既有 adapter `uk_sporting_life_detail`；`human_reviewed_reference` |
| 交叉验证 | Racing Post（仅限 G1 且遵守既有许可：≥300s/次、≤5 次/日）、irishracing.com | RP 许可不覆盖 G2/G3 |
| 赛历公布节奏 | Flat 前一年 9-10 月；Jump 赛季书春季 | Jump 跨年赛季按 local_date 归年 |
| TRA 路线 | 完整覆盖 | 已在 standing policy |

## 爱尔兰

| 用途 | 来源 | URL / 说明 |
|---|---|---|
| 年度全集/赛程 | **HRI RÁS Flat Pattern 年册 PDF** + ICS 爱尔兰章节 | `https://www.hri-ras.ie/flat-pattern-races`（2026 版直链 `.../getmedia/<GUID>/2026-FlatPattBook.pdf`）；索引节 `Mon DD Track Name … Gr N` 每年 72 行可机械解析。历史年份官网不留直链，**GUID 经 Wayback 快照恢复**（已验证 2025 版流程）。障碍赛另有 National Hunt Pattern 年册（分 Part 1/2 跨年，5 月行须以正文日期证据定年） |
| 全年赛期历 | HRI 年度 Fixture List | `https://www.hri.ie/.../2026-Irish-Racing-Fixture-List-(Weekly).pdf`；**2027 版已于 2026-09-24 公布** |
| 赛果（官方） | HRI RÁS results | 日列表 `https://www.hri-ras.ie/results?date=YYYY-MM-DD&venue=XX`（马场两位代码，如 Curragh=CU）→ 单场 `…/results/race-result/?date=…&race=HHMM&venue=XX`；服务端渲染，全出走面板。**注意：`N ran` 页头计数 = 完赛名次数（不含 fell/p.u./u.r./N.R.）**；无 SP 仅 Tote；冠名页注册名在 purse 段 `(Registered as …)` |
| 交叉验证 | irishracing.com | 结果页 `https://www.irishracing.com/raceresults/<Weekday-DDth-Mon-YYYY>/<Course>/<HHMM>`；含 SP；已被既有 uk/france 详情源复用 |
| 赛历公布节奏 | **前一年 9 月下旬**（HRI 新闻稿） | 9 月底触发次年全国对账 |
| TRA 路线 | 完整覆盖（2025 年 2,892 场） | 可登记；加入 standing policy 待实施 |
| catalog adapter | `hri_pattern_catalog`；详情 `hri_ras_result`（官方）/ `ireland_irishracing`（交叉） | |

## 法国

| 用途 | 来源 | URL / 说明 |
|---|---|---|
| 年度全集/赛程 | France Galop 官方 groupes/listed PDF（平地 + 障碍两册） | 例：`groupes_listed_plat_2026_v7.pdf`、`groupes_listed_obstacles_2026_v4.pdf`；版本号滚动更新 |
| 赛果 | France Galop 官方结果（当前重定向认证页，不稳定）→ ZEturf 兜底 | 既有 adapter `france_zeturf_detail`；France Galop 恢复可访问后优先切回 |
| 交叉验证 | Geny / irishracing / Racing Post（G1 许可内） | |
| 赛历公布节奏 | 当年初滚动版本（v1→v7…） | 年内需按版本号重抓对账 |
| TRA 路线 | 量级可用 | 已在 standing policy（另有 zeturf result-only 兜底） |

## 美国

| 用途 | 来源 | URL / 说明 |
|---|---|---|
| 年度全集/赛程 | TOBA/AGSC American Graded Stakes 官方年表 | `https://toba.org/graded-stakes/{year}-races/` |
| 已赛赛事缺赛果时补查 | Equibase 主站官方单场成绩单 | 网站须始终免费。仅限极低频次的赛果查询，优先复用留存 PDF。可用单场链接、文件摘要及本次访问结果见[来源核验清单](changes/us-race-automation/equibase-result-evidence.json)。 |
| 平地赛果 | DRF chart 与既有合格补源 | [美国平地赛果采集](changes/us-race-automation/flat_results.md)。历史流程保留 HRN 备用入口 `us_hrn_detail`，HRN 缺结果块时仅采用出马表。 |
| 交叉验证 | ICS 美国章节 / DRF | |
| 赛历公布节奏 | 前一年末 TOBA 年表 | |
| TRA 路线 | 北美全量属 regional add-on（未购） | 主用既有源；standing policy 已有 united_states TRA 路线 |

### 美国已赛场次缺赛果时的 Equibase 查询入口

先用 Umanews 的赛事记录或历史目录目标固定年份、当地日期、赛场和场次。排除取消场次、分场父页和已有正式赛果的重复记录。网站持续免费及极低频有限查询的约定适用。

后台「赛事」及「历史赛事目标」详情页为已赛、缺赛果且可识别赛场的美国记录提供 **Equibase 单场补查**。进入表单只读取本站数据。核对赛场及场次并提交后，优先按记录的 `official_result_chart` 来源、场次、URL 和 SHA-256 读取私有原件。原件位置为 `RACE_DATA_RAW_ARTIFACT_ROOTS` 下的 `equibase/<sha256>.pdf`。校验失败时提示检查原件。

需要外查时，此入口由所有有修改权限的后台人员共享滚动 1 小时最多一次的额度。数据库先保留时隙，再将浏览器转到官方单场页。重启、双击或换场次都沿用同一额度，保护页和超时也计入。该上限是本站设置；一次打开官方网页可能加载多个页面资源。准实时调度没有该入口的调用路径。

**Equibase 主站**。在 Results 菜单打开 Historical Charts，选择 Track、Month、Year，按 Search 后点当地赛日。在赛日页核对赛名，点对应的 Race 编号。单场页应实际显示内嵌成绩单，核对页首的赛场、日期、场次及 Fin 名次栏。仅看到赛日索引、空白查看器或保护页时，保持缺口。[历史查询入口](https://www.equibase.com/premium/eqbRaceChartCalendar.cfm?SAP=TN) · [Keeneland 赛日实例](https://www.equibase.com/premium/eqbPDFChartPlusIndex.cfm?tid=KEE&dt=4/20/2024&ctry=USA) · [第 8 场官方赛果](https://www.equibase.com/premium/chartEmb.cfm?track=KEE&raceDate=04/20/2024&cy=USA&rn=8)

**其他网站发布的 Equibase 数据**

- **有 America’s Best Racing 赛事页的比赛**：在[赛事目录](https://www.americasbestracing.net/races)或搜索引擎按年份和正式赛名定位详情页（可用 `site:americasbestracing.net/races 年份 英文赛名`）。查看当届 **all results**、退赛栏和该表的 Equibase 署名，核对赛场、日期、场次和实际参赛数。仅有历届冠军或前三名时保留完整赛果缺口。[Elkhorn 实例](https://www.americasbestracing.net/races/2024-visitlex-elkhorn-s)
- **肯塔基德比历史赛果**：从[主办方资料目录](https://www.kentuckyderby.com/media-guide-info/)按年份选单场 chart。核对 PDF 页首日期、赛场、场次和赛名，并核对文末 Equibase 署名。保留未完赛和退赛的区别。[2017 年官方原表](https://www.kentuckyderby.com/wp-content/uploads/sites/2/2023/10/Kentucky-Derby-2017-Always-Dreaming.pdf)
- 两种入口都应记录实际提供页面的站点及数据署名。先前直接请求 Equibase 主站的单场标准 PDF，返回 HTTP 200 的访问保护页。此响应计为零条赛果。两种已验证的发布入口各有覆盖范围，本次未启用自动轮询。[缺口与逐场核验](changes/us-race-automation/equibase-result-evidence.json)

## 澳洲（赛季 8 月 1 日-次年 7 月 31 日）

| 用途 | 来源 | URL / 说明 |
|---|---|---|
| 年度全集/赛程 | **Racing Australia 官方 Group/Listed 全国日期表** + ICS 澳洲章节 | `https://racingaustralia.horse/arb/Group_ListedRaceDates/{season}.aspx`（如 2025-2026）；服务端渲染单表，含日期/州/马场/级别/途程；2025-26: G1×76/G2×97/G3×174。**新一季表约 7 月发布，发布前次年 8-12 月挂账** |
| 分级变更官宣 | Asian Pattern Committee / ARF 公告 | 每年 7 月（如 2026-27：Apollo Stakes 升 G1、Stan Fox 降级） |
| 赛果（官方） | RA 分州赛果 | `https://racingaustralia.horse/FreeFields/Results.aspx?Key={YYYYMonDD},{STATE},{Venue}`（一日一页含全部场次，`table.race-strip-fields`）；**滚动保留窗口约 11 个月**，出窗页面返回 "not currently available"（fail-closed 挂账，不臆造） |
| 赛果兜底 | justhorseracing.com.au | 与 RA 同构 race-strip-fields；URL 含 slug+数字 ID 不可机械构造，需检索发现；个别大热场（Melbourne Cup）无 SP 列 |
| 交叉验证 | Racenet（对固定 UA 403，暂不可用）/ breedingracing.com | breedingracing 含冠军/父系 |
| 赛历公布节奏 | 各州 4-6 月（RV 2026-04-30）；7 月 RA 全国表刷新 | 赛季 8/1 开始前落地；**赛季跨年按 local_date 归年** |
| TRA 路线 | 仅 group 级（2025 年 403 场），全量为 regional add-on（暂不可购） | 不作主源；可做 G1 级临近补充 |
| catalog adapter | `racing_australia_pattern_catalog`（已存在）；详情 `racing_australia_results` / `just_horse_racing_results` | |

## 德国

| 用途 | 来源 | URL / 说明 |
|---|---|---|
| 年度全集/赛程 | **Deutscher Galopp 官方 Renntermine PDF** + ICS 德国章节 | `https://www.deutscher-galopp.de/gr-wAssets/docs/renntermine2026.pdf`（2026: G1×7 / G2×9 / G3×26）。注意：历年 PDF 不保留（2025 版 404 且未归档），2025 日期用 Wayback `…/gr/renntage/ergebnisse/` 快照链重建（每份约覆盖 50 个赛马日，含 Gruppe I/II/III 标注） |
| 赛果（官方） | Deutscher Galopp 赛果页 | `https://www.deutscher-galopp.de/gr/renntage/rennen.php?id={race_id}&d={YYYYMMDD}&s=R`；服务端渲染、字段全（名次/马号/闸位/头马距离德语原文/奖金/马主/练马师/骑师/负磅/赔率），表尾 STARTER/NICHTSTARTER 自校验。**race_id 无年份导航，历史只能从 ergebnisse 索引（现网约 14 周滚动窗）或 Wayback 快照获得** |
| 交叉验证 | galopp-sieger.de（历年冠军库）/ turf-times.de 年度 black-type 汇总 | galopp-sieger **仅 HTTP** 且 ISO-8859-1；只列冠军+前三，适合冠军级交叉 |
| 解析注意 | | 出赛表马名带角色后缀（`O.`/`Sb.`/`Skl.` 等）需剥离；ICS 缩写与官方全称别名（`v`≈`von`）；renntermine PDF 存在连字错位需白名单对账 |
| 赛历公布节奏 | 前一年 12 月中旬，1 月修订 | 12 月触发次年对账 |
| TRA 路线 | 仅 group 级（2025 年 74 场） | 不作主源 |
| catalog adapter | `deutscher_galopp_pattern_catalog`（已存在）；详情 `deutscher_galopp_result` | |

## 中东（阿联酋 + 沙特；卡塔尔/巴林仅 ICS 收录时）

**级别认定必须以 ICS 为准**：阿联酋为 ICS Part I（2026: G1×7 / G2×13 / G3×13，全部国际认可）；沙特为 Part II（本地等级仅国内有效），仅沙特杯赛日 7 场经单独评审获国际认可（Saudi Cup G1、Neom Turf Cup G1、Riyadh Dirt Sprint G2、1351 Sprint Turf G2、Red Sea Turf G2、Saudi Derby G3〔2027 起升 G2〕、Custodian of the Two Holy Mosques Cup G3）。本地宣传的"G1"不得直接采用。

| 用途 | 来源 | URL / 说明 |
|---|---|---|
| UAE 全集/赛程 | **Dubai Racing Club Carnival 赛程+条件 PDF** | `https://drcwebblob.blob.core.windows.net/drcwebmediacontent/…/Dubai Racing Carnival {season} Race Schedule and Conditions.pdf`（ Carnival 16 赛日；PDF 有叠字/日历网格噪音，需清洗规则）；**DWC 赛日不在 PDF 内**，由 ERA 整日场头补齐 |
| UAE 赛果（官方） | Emirates Racing Authority | **真实数据端点（2026-09 实测）**：外壳页 `/racecard/{date}/{raceNo}/results` 为 htmx 懒加载，数据走 `GET https://emiratesracing.com/ajax/racecard-results-all?date=YYYY-MM-DD`（一整日一次请求，全部场次名次/骑师/练马师/负磅/SP/时间/差距）与 `/ajax/racecard-results?date=…&race=N`（单场）；纯 GET 可用，无需 Sprig 重放 |
| 沙特全集/赛程 | JCSA 官网 API + 沙特杯官网 | 月历 `https://jcsa.sa/api/race/en/{year}/{month}`；赛季 11-4 月 |
| 沙特赛果（官方） | JCSA meeting API | 赛日卡 `https://jcsa.sa/api/meeting-info/en/{yyyymmdd}/0/All/False` → 单场 `…/{raceNo}/Results/True`（名次/马名内联 J/T/O/负重/评分/时间/差距/奖金，**无赔率**）；注意同名国内赛（Local Gr.1）与国际场区分，级别以 ICS 白名单为准；COTHM Cup 在独立赛日（2025-01-25/2026-01-17），不在沙特杯周末 |
| 交叉验证 | horse-races.net / TDN / America's Best Racing | |
| 赛历公布节奏 | DRC 前一年 7 月；JCSA 前一年 8 月中旬 | 赛季 11 月-次年 4 月，跨年按 local_date 归年 |
| TRA 路线 | 阿联酋 223 场/年（group 级），沙特≈无 | 官方为主 |
| catalog adapter | `middle_east_official_pattern_catalog`（已存在，providers: era/jcsa/qrec/bahrain_turf_club/tjcis）；详情 `era_racecard_results` / `jcsa_meeting_results` | 生产地区键为单一 `middle_east`，国家经 series key 前缀（united-arab-emirates/saudi-arabia）与 source_refs 区分；卡塔尔/巴林仅 ICS 收录场次（暂无官方抓取源，挂账） |

## 临近同步（出马表/赛果/状态流转）路线现状

- 已登记路线全部为 TRA：france / hong_kong / japan(jra+nar) / ireland / united_kingdom / united_states（`runtime/policies/race_data_sync/standing_policy.json`）；sporting_life / zeturf / horse_racing_nation 为 result-only 挂接兜底。
- **已知缺陷**：日本 TRA free 出马表返回空导致身份发现无产出、赛事不登记（2026-09-20 根因报告）；census 只收未开赛赛事、T+5 后身份发现停止、SLO 只监控已登记集合。修复属阶段 3。
- TRA 合同 registry（`runtime/policies/race_live/source_registry_the_racing_api_free.json`）有 `valid_until` 与 31 天 `verified_at` staleness 门禁，到期前必须续验。
