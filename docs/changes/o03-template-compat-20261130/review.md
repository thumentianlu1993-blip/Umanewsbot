# O03 合成模板八列/九列版本兼容候选

## 问题与范围

基线 `094750924e5c0cbd2004cc3d66c2f759de7d456a` 的页面已有九列（负重位于练马师与时间之间），但 O03 v6 合同仍按八列定位时间和赔率。原实际模板测试 23 项产生 77 failure / 3 error（80 个子用例失败），首故障为 `role_structure`，不能作为真实采集/生产故障依据。

本轮仅修改合成观察器、测试装配与独立版本证据。调用扫描表明 `parse_template_render` 仅由测试引用；它不访问网络、数据库，不在实时采集入口中。成功仅为 `template_fixture_verified`，`synthetic_only=true`、真实来源/权限均 false、SLA unverified。页面模板、CSS、真实 evidence origin/permission/proof、速限和资源上限未改。未做生产访问、发送、发布或赛果补录。

分支 `codex/o03-template-compat-20261130` 从 main 基线独立建立，不含 PR #336 的赛果修复与 CI fixture 修复，PR 3 不在此分支。原工作树和测试库未改动。

## 版本及独立真值

| 合同 | 表格 | envelope | 证据 | 渲染来源 |
|---|---|---|---|---|
| v6 / body v1 | 八列 | v2 | v1 | 原固定 v6 模板，另与原 v1 无 projection 原件比较 |
| v7 / body v2 | 九列 | v3 | v2，仅增合成缺失负重字段 | 当前真实 Django 模板，另与固定 main 原件比较 |

profile、candidate descriptor、envelope、mapping、tuple 必须版本一致，禁止依据 HTML 列数猜测。旧 v1/v6 JSON 原件未改，并逐文件钉住哈希。当前模板/CSS 原件取自 main 固定 SHA；观察器实现单独钉在 `79985f267d1e2a09614f089bd29700037dd5857d`，避免把修改后实现伪称为 main 内容。

新增真值只有手写 `display-delta.json`：原 25 个 DTO 的负重均缺失，strict 为 `—`，legacy 为 `-`，新增列位置固定为第六列。派生器不调用观察器、不读渲染输出；保留旧 body 其他字段，仅加这一列/缺失值并重算被改变内容的摘要及绑定。非空负重不在本次批准的合成范围，拒绝；不创造真实负重来源权限。

保留原 25 个正/缺失样本及 72 个负向样本。新增历史测试类完整继承旧矩阵，九列使用当前真实模板运行原矩阵。新增两版混装、列缺失/重排/重命名、角色注入/缺失、伪造负重/嵌套标签、真实身份/来源/权限伪装拒绝测试。新增 schema 对照断言确认来源权限/资源合同不变。CI catalog 增加测试，未移除 label、skip 或收窄门禁。

## 可复验收据

运行目录：`/Users/mentianlu/.codex/runtime/o03-template-compat-20261130`。Python：`/Users/mentianlu/Code/umanews/.venv/bin/python`（3.12）。测试均为 `SimpleTestCase`，不需数据库。

```sh
DB_ENGINE=sqlite /Users/mentianlu/Code/umanews/.venv/bin/python server/manage.py test stable.test_public_probe_template_adapter stable.test_public_probe_template_glue stable.test_public_probe_template_versions -v 2
/Users/mentianlu/Code/umanews/.venv/bin/python -m unittest discover -s scripts/tests -p 'test*impact*.py' -v
python3 .codex/scripts/check_workflow_contract.py --root .
git diff --check
```

- `baseline-red.log`：原 23 项、80 子用例失败。
- `version-red-contract.log`：版本正例在兼容实现前因 `unknown_profile` 失败；`version-red.log` 为更早缺少新合同的搭建失败，不能单独作为行为 RED。
- `pinned-matrix-green.log`：最终固定 descriptor 的双版本 47 项全通过（30.505 秒），哈希见交付收据。
- `tool-tests-final.log`：测试选择/执行工具 73 项回归全通过；旧目录误写的 `tool-tests.log` 保留且已被替代。
- `github-governance.json`：main、required `test-plan-gate`、空 hooks/rulesets；所有仓库工作流仅测试/显式 research，无 push 或 PR 自动生产部署。此次只开独立 Draft PR。

## 审阅与回退边界

本地 GREEN 不代替独立 review 或远端门禁。由于独立分支不含 #336 中已修的 15 个旧 fixture 失败，若 CI 因 catalog/rules 变化选择 full，需逐 ID 对照，不把这些失败改成预期、不合并红门。未批准前不把本合同变更并入 #336。

代码回退为撤回本 PR；已运行的合成观察收据不得冒充真实生产验收。没有数据库迁移、配置、服务或数据回滚动作。合并/发布依根 AGENTS.md；本轮停在独立审阅门。
