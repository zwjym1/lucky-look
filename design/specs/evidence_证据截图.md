# 规格：证据截图自动采集 · 任务名 `evidence` · 分支 `gpt/evidence`

作者：Claude（设计）　实现：GPT/Codex　审核：Claude + 用户

## 0. 工作目录（重要，和上一个任务不同）
Claude 同时在 `F:\ai\claude\o4_project`（master）上工作。**不要在这个目录里切分支。** 先建独立工作区：
```
cd F:\ai\claude\o4_project
git worktree add ..\o4_gpt_evidence -b gpt/evidence
cd ..\o4_gpt_evidence
```
之后所有修改、运行、提交都只在 `F:\ai\claude\o4_gpt_evidence` 里进行。

## 1. 目标
评审规则：需要截图的评分项没有截图就是 0 分。写一个可重复运行的脚本，从真实运行的服务里自动截出全部截图证据，放到 `submission/screenshots/`，并生成一份清单。截图必须是真实页面的真实状态，不许改页面、不许伪造数据、不许 P 图。

先读：`submission/src/server.py`（路由）、`submission/src/o4/ops.py`（运营接口：import / publish / window / fault / simulate / user / modify / versions / rollback 等）、`submission/src/web/play.html`、`submission/src/web/ops.html`，以及资料包里 `02_协议与评分/验收项目与评分细则.md` 第 3.1、3.3 节（如果本机没有资料包，就以本规格为准）。

## 2. 允许修改的文件
- 新增 `submission/src/tools/capture_evidence.py`
- 新增 `submission/screenshots/*.png` 与 `submission/screenshots/manifest.json`
- 新增 `design/gpt_reports/evidence.md`
- 其他文件一律不改。页面上如果发现 bug，**不要修**，写进报告，由 Claude 修。

## 3. 运行方式
- `python tools/capture_evidence.py`（在 `submission/src` 下运行）：自己启动服务 `server.py --port 8090 --db runtime/evidence.sqlite3 --fresh`（用 subprocess，结束时关闭），全部走 HTTP 接口准备状态，再用 Playwright 截图。
- 依赖：Playwright for Python（只是取证工具，服务本身不依赖它）。没装就 `pip install playwright` 后 `python -m playwright install chromium`；若下载浏览器失败，可用本机 Edge：`chromium.launch(channel="msedge")`。
- 不需要大模型密钥；不要读取或打印 `O4_LLM_API_KEY`。
- 脚本可重复运行，每次结果一致（固定 user_id，例如 `ev_new`、`ev_win` …）。

## 4. 要截的图（文件名固定）
消费者页：视口 375×812，deviceScaleFactor 2，`/play?ui=en&uid=<固定id>`，默认整屏截图（`full_page=False`），个别注明整页。中文版另截一份同名加 `_zh` 后缀（`ui=zh`）。

| 文件名 | 评分项 | 怎么得到这个状态 | 画面里必须看得到 |
|---|---|---|---|
| CX-E01.png | 三秒看懂 | 新用户首次打开 | 标题、"抽吊牌→二选一→赢奖品"三步、最高奖、开抽按钮 |
| CX-E02.png | 概率与名额公示 | 滚到赔率条/打开"概率与规则"区域（整页截图也可） | 每档奖品名称、概率、剩余名额 |
| CX-E04.png | 中奖反馈 | 用"必中"的方式拿到一次中奖：import 一份只有一档 probability=1.0 的配置并 publish 后抽一次；**截完要恢复原演示配置** | 奖品名称与数值、怎么使用的说明 |
| CX-E05.png | 未中奖承接 | 同理用 probability=0 的配置（或一档极小概率）抽一次 | 未中奖文案 + 下一步引导（继续挑单品/搭配/分享） |
| CX-E06.png | 次数用完 | 同一用户把次数抽完 | "次数用完"的明确提示与分享得次数入口 |
| CX-E07_not_started.png / CX-E07_ended.png | 未开始/已结束 | `/ops/api/window` 切到 not_started、ended 后打开页面；截完切回 open | 明确的"未开始/已结束"提示，开抽按钮不可用 |
| CX-E08.png | 已抢光 | 用一档小库存配置把该档抽完（或 simulate），再打开页面 | 某档显示"已抢光/剩 0"，其他档显示剩余 |
| CX-E11.png | 375px 完整可用 | 完成一轮（抽→挑）后的整页截图（`full_page=True`） | 无横向滚动；检查 `document.documentElement.scrollWidth <= 375`，写进清单 |
| CX-E12.png | AI 文案不许诺 | import 并 publish `submission/eval_outputs/G01.json` 里的 config（它的文案由大模型生成），用新用户抽到一次未中奖后截图 | 页面上的活动文案 + 未中奖结果，文案中没有"必中/保证得到"之类承诺 |

运营台：视口 1280×900，`/ops`，必要时整页截图或对某张卡片 `locator.screenshot()`。

| 文件名 | 评分项 | 怎么得到这个状态 | 画面里必须看得到 |
|---|---|---|---|
| OPS-02.png | 校验拦截 | import 一份概率和 > 1 的配置（或在 JSON 编辑器改概率后点校验） | 红色拦截横幅与原因，发布按钮不可用 |
| OPS-03.png | 补全展示 | import `submission/eval_outputs/G02.json` 的 config（含 assumptions） | "系统补全"标记与补全参数表 |
| OPS-04.png | 差异视图 | import 一份配置作为修改（`as_modification: true`，在当前配置基础上改两个字段，例如 per_user_draws 和一档库存） | 修改前/后差异表 |
| OPS-07.png | 跨站点复用 | 用运营台"复用"页签：若需要大模型就改用 import `submission/eval_outputs/M03.json` 的 config（M03 是跨站点复用的评测输出） | 新站点的币种、时区、语言 |
| OPS-08.png | 规则摘要 | 任一草稿 | 人话规则摘要卡 |
| OPS-01_preview.png / OPS-05_user.png / OPS-06_versions.png | 视频项的补充截图 | 草稿预览手机框；用户查询（同一用户修改前后已用次数）；版本列表与回滚按钮 | 对应界面 |

## 5. 清单 `submission/screenshots/manifest.json`
```json
{"generated_at":"ISO 时间","server":"http://127.0.0.1:8090","items":[
  {"file":"CX-E01.png","item":"CX-E01","ui":"en","viewport":"375x812@2","state":"新用户首屏","checks":{"scroll_width":375}}
]}
```
`checks` 里放脚本断言过的事实（例如 E04 页面上出现的奖品名与配置里的 reward 一致、E11 的 scroll_width）。任何断言失败就让脚本以非 0 退出，不要输出半成品。

## 6. 验收
1. `python tools/capture_evidence.py` 一次跑完，退出码 0，生成上表全部文件（含 `_zh` 版）和 manifest。
2. 截完后服务恢复到原演示配置（脚本最后 GET `/api/activity` 断言 activity_id 是 `data/demo_activity.json` 的）。
3. 每张图肉眼检查：是对应状态、没有遮挡、没有空白、没有调试信息。
4. `git diff master --stat` 只包含允许的文件。
5. 报告 `design/gpt_reports/evidence.md`：每张图一句说明 + 发现的页面问题清单（不修）。

## 7. 不要做
- 不要改页面或服务来"凑"截图；不要伪造状态（例如直接改 DOM）。
- 不要截视频；视频项（CX-E03/E09/E10、OPS-01/05/06）由用户录制，这里只做补充截图。
