# Cheltenham 2026-12-11 George Stevens Handicap Chase 漏赛果

## 对象与公开事实

UmaFans 赛事主键 21017，公开 slug 为 `uk-60948-2026`。英国主源 The Racing API（TRA）的赛事 ID 为 `rac_32306288794`，Sporting Life 本届详情 ID 为 951302。Cheltenham 当日 14:25 GMT 场实际于 14:25:38 开跑，头马用时 6 分 42.85 秒。Sporting Life 标为 WEIGHEDIN，实跑 6 匹。两份来源逐匹一致。[UmaFans](https://www.umafans.run/races/2026/uk-60948-2026/) · [Sporting Life](https://www.sportinglife.com/racing/results/2026-12-11/cheltenham/951302/george-stevens-handicap-chase-premier-handicap-gbb-race)

| 马号 | 马匹 | 赛果 |
| --- | --- | --- |
| 7 | In d’Or | 1 |
| 5 | Monbeg Genius | 2 |
| 1 | L’Homme Presse | 3 |
| 2 | Gerri Colombe | 4 |
| 6 | King Turgeon | 5 |
| 4 | The Changing Man | PU，拉停，计入出走 |
| 3 | Favori De Champdou | NR，未出走，无名次 |

## 生产证据

以下时间使用 UTC。12 月 11 日 14:24:06，赛时、赛卡检查点均成功，7 个马匹槽位都有 TRA 马匹 ID，3 号状态已经是 scratched。14:25 生命周期进入 running。14:47 的首次覆盖检查记录 scheduled_failed，后续沿既有退避重试。赛果检查点留存的同一错误连续出现 7 次，覆盖 12 月 11 日 20:09 至 12 月 12 日 02:15。首次覆盖告警时段的 worker 标准输出未取到逐次错误栈，不能把这 7 次计作全晚的全部尝试。

采集进程实际发布版本为 `8ff519add1fc45a6d6359b60f9e1f4ab7fc1c21b`。对容器实读校验，英国编排和解析模块分别与该提交中的 SHA-256 `8933da1b84c483f4528abea3846879112940412546980c45b172beaeeae32014`、`d788175042b69b55acbf73f4f7eedd57ebee13cb44844aca765805b1e29ed45b` 一致。这两份文件也与修复前 main 基线 `d16b1f300` 一致。

| 已核验证据 | SHA-256 |
| --- | --- |
| 故障归档，46,430 字节，含两份响应和调用栈 | `528f550f3864e9a2466adc5e640b36818f7d9ed98fa353c65d47442f5bae1c7d` |
| TRA 赛后卡表 | `16016d1740d1eb695d14227124707d6d6f279bd8ca05bb7090b0ba5d5db0c0fa` |
| TRA 单场赛果 | `a771f0c7aba2c8b46b293db202ffb77d6365a97cc383083c9fd99bf1e9473e01` |
| 12 月 9 日赛前卡表中直接记载马号的原页 | `0f2e44a610fedc370a055ea5fd496a4c9b4fc4bfd83d20ea221fd68e448cf939` |

已绑定的来源身份 655 保存了马匹 `hrs_17474499`、名字 Favori de Champdou 和原字段 number=3。赛后卡表同一马匹的 number 变为 NR；赛果单独列出了其名字和其余六匹的终态。旧编排仅在 declared 阶段复用赛前原号。进入 result 阶段后，它为这个唯一缺项请求 Sporting Life 的当日索引。留存栈指向 `_sl_numbers → load(当日索引) → fetch_source_page`，收到 HTTP 403 后中断，尚未选择该站详情或进入正式赛果验收和保存。错误码 `jra_http_403` 来自共享传输函数。线上读取时无赛果行，12 月 12 日 03:10 的公开详情仍为“赛期已过，资料待补”。

正常对照取自同一英国 TRA 赛果检查点。12 月 6 日 Kelso 的 Tradesmen’s Plate H’Cap Hurdle（赛事 21016）已有 11 行赛果，正式版本 2065；12 月 5 日 Sandown 的 Tingle Creek（赛事 18670）已有 6 行，两个赛果版本 2032、2041。两场均已 finished。[Kelso](https://www.umafans.run/races/2026/uk-82-2026/) · [Sandown](https://www.umafans.run/races/2026/united_kingdom-united-kingdom-tingle-creek-trophy-stp-2026/)

## 修复和复验

英国赛果先从已绑定的同场完整赛前观测补退赛马的号码，校验赛事 ID、日期、场地、开跑时刻、马匹 ID、马名、号码占用和原卡逐行字段。赛前原卡、当届卡表、赛果的开跑时刻按绝对时间比较。赛果尚未到齐时，从整张当届卡表按数值检查已占用马号。马号来源记录具体页的散列与采集时间。仅移除已补齐的对应缺项；赛果名次、实跑终态和完整性由当届赛果与赛后卡独立确定。原卡证据不足时继续走原有的同场全名单补证。版本比较保留英国原件中的 time 和 btn 原值。公开页将差距 .75 显示为 0.75 马身；拉停马的时间和差距占位符作为缺失值展示。

可复用的最小样本在 `server/stable/test_uk_collection.py 的 cheltenham_case`，保留赛场、马匹身份、号码、名次和终态。私有原件没有入库。修前失败用例复现了同一索引 403。修后本地 PostgreSQL 的英国采集、解析、工作流、赛前、身份恢复和发布约束六个模块共 75 项通过。另在生产 worker 的提交上仅替换修复模块，用保留的两份完整响应与原赛前观测在独立库复演，走单场 claim、写入、公开详情 GET、再次 claim。七匹逐行展示、两种无名次终态、running → finished 及重跑版本数均通过。生产数据库始终只读。

## 单场恢复与回滚

1. 发布前重新读取赛事 21017、来源身份 655、外部 ID、来源策略、写入所有者、手动锁、现行结果版本和检查点。如果已由定时重试修复，先逐匹验收，免去重复补采。
2. 按发布协调流程固定候选镜像与上一版可恢复镜像。两个采集 worker 更新英国编排和解析，Web 更新英国 TRA 公开行的时距格式；无需迁移、改配置或改开关。切换前保存受影响 worker 的实际镜像摘要，以及本场赛前卡、参赛关系、现有赛果版本/投影指针、赛事状态、来源绑定和检查点的一致性备份。恢复前验证备份可读。
3. 发布后优先等现有赛果检查点领取本场。若需定向补采，使用现有 `claim_multisource_events(event_ids=[21017], historical=True, now=…)`，校验唯一 claim 的赛事及来源后调用 `run_multisource_claim`。原有租约、请求预算、人工锁和版本校验继续生效。此场预期只需已绑定的 TRA 单场卡表及赛果；人工补采须在同一进程内先安装以下请求边界。该段包裹领取后的正式执行入口，额外请求在发送前终止。

   ```python
   from unittest.mock import patch
   from stable.services import uk_collection as uk

   allowed = {uk.api_url(kind, race_id='rac_32306288794') for kind in ('card', 'result')}
   request = uk._request

   def bounded(url, **options):
       if url not in allowed:
           raise ValueError('single_event_scope')
       return request(url, **options)

   with patch.object(uk, '_request', side_effect=bounded), patch.object(
       uk, '_sl_numbers', side_effect=ValueError('single_event_supplement_out_of_scope')
   ):
       outcome = run_multisource_claim(claim=claim, now=timezone.now())
   ```

4. 对照上表逐匹验收公开详情、正式版本、检查点成功时间、实跑数与退赛行，核查缓存更新后的页面。再次消费相同结果应保持七行和同一正式版本。检查点被占用时等待其正常结束。
5. 程序异常时恢复本次切换前的 worker 镜像。若已产生错误数据，仅在现行版本仍等于本次新写版本时，持发布锁及该场写入锁，按备份恢复该场的版本指针、结果投影、状态、相关参赛行及检查点，保留故障证据。若出现后续人工或来源修订，先比对差异，避免覆盖较新的结果。恢复后重读数据库和公开页。
