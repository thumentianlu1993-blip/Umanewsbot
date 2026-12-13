# 法国 PMH 赛果发现与兜底

## Durtal 第四场

2026-12-13 法国 14:30，北京 21:30。21:17 的 France Galop 详情已有 P6261、七匹最终名单和时间。旧解析器把 ARRIVEE NON ENREGISTREE 判成未知阶段。终榜 ARRIVEE OFFICIELLE 同样失败。22:07 仍为 time_unknown、not_scheduled。Geny 默认目录不含此场，未建立来源身份、登记或赛果任务。France Galop 的线上路线只供赛前检查。#348 解决时间提取，另按独立单场清单补齐数据。

稍后核验 [Geny PMH 目录](https://www.geny.com/programme/2026-12-13/orga/PMH) 找到 [1704515](https://www.geny.com/course/1704515-2026-12-13-durtal-prix-des-guilledines/arrivee-rapports?orga=PMH)，不据此推断首次发布时刻。[France Galop](https://www.france-galop.com/fr/course/detail/2026/P/RzVIWXM4NTE1bVcxeHF6bTRhdTRpdz09) 与 Geny 的顺序均为 2、4、1、7、6、5、3。冠军计时精度分别为百分之一秒和十分之一秒。

## 链路

- Geny 优先。仅在新版本路线的默认目录无匹配时，巴黎赛日前四天至翌日再读取同日 PMH 目录一次。只接受精确的 orga=PMH，编号卡与终榜保留参数，限定同一赛事 ID、日期、标题、场地和 C 场次。沿用浏览器同源资源和一次重载限额。
- France Galop 不参加常规候选轮转。赛后两天内 Geny 缺场或 PMH 已有编号卡但未出结果时，若有赛前留存的 PMH 独立名单且无现有赛果，验证本届官方详情。已绑定 Geny 时通过原有不完整结果重试和备用绑定切换。没有可采信的名单、日期/场次/场地/马名/赛时冲突、非正式或缺行时禁止发布。不由榜单自行推导人数，无法识别的退赛和非完赛状态留待核实。
- 新路线仍需来源策略、身份解析、数据库租约、写入仲裁及现有公开投影。仅生成赛果。保留前驹差距与公斤，官方计时只取获胜时间。旧配对回执通过三份摘要在公开读取时识别前驹差距，不更改底表。

正式编号卡早于赛前候选时，可使用开赛前的受审 Geny racecard 观测。临时榜不进入正式投影。已有马名仅在同一马号且只差大小写、重音时沿用原拼写，官方原名留在观测证据。卡、榜和已绑定的 PMH 场次或赛时不一致，以及已有退赛证据时均停止自动兜底。
