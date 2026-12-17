# 规格：上线前预演（Dry Run）· 任务名 `dryrun` · 分支 `gpt/dryrun`

作者：Claude（设计）　实现：GPT/Codex　审核：Claude + 用户

## 1. 要解决的问题
运营用一句话生成活动草稿后，在发布前只能看到"概率、库存"这些静态数字，看不出：
- 哪一档奖品会在活动第几天发完，之后的用户是不是一直抽不到；
- 实际中奖率会不会因为"每人中奖上限 / 库存不足"而明显低于标称中奖率；
- 这场活动大概要花多少钱（按币种分开）；
- 会不会有大量库存到活动结束都发不出去。

**预演**：在发布前，用和线上完全相同的发奖规则，在内存里模拟 N 个用户在活动时间内陆续参与，给出库存消耗曲线、发完时间、成本和风险提示。**不写数据库，不影响线上任何数据。**

## 2. 允许修改的文件
- 新增 `submission/src/o4/dryrun.py`（核心，纯函数，无 I/O）
- 新增 `submission/src/tools/test_dryrun.py`（验收测试，标准库 unittest）
- `submission/src/o4/ops.py`：只新增一个方法 `api_dryrun`（路由按现有约定 `getattr(self, "api_" + path)` 自动生效，不改别的方法）
- `submission/src/web/ops.html`：只新增"上线前预演"卡片及其脚本，不改动现有卡片的结构与行为
- 新增 `design/gpt_reports/dryrun.md`

## 3. 发奖规则（必须与 `o4/engine.py` 的 `draw()` 完全一致，先读那段代码）
每次参与按顺序：
1. 用户剩余机会为 0 → 这次不算参与（真实服务返回 429）。机会规则：`limits.per_user_draws`；`limits.reset_period == "daily"` 时按活动时区的自然日重置。分享奖励次数（`gameplay_rules.share_bonus_draws`）**预演不计入**，在结果里注明。
2. 按各档 `probability` 抽一个档位（累加区间，落在剩余区间 = 未中奖）。
3. 抽中某档但用户已达 `limits.per_user_wins`（不为 null 时）→ 记为 `win_limit`，不中奖，照常消耗机会。
4. 抽中某档但该档 `issued >= stock_total` → 记为 `sold_out`，不中奖，**不回落到其他档**。
5. 否则中奖，该档 `issued += 1`。

## 4. 模拟模型
- 输入：`config`（完整活动配置，就是运营台草稿 JSON）、`participants`（用户数，默认 10000，范围 100–200000）、`draws_per_user`（每人尝试次数，默认 = `per_user_draws`；daily 时表示每天尝试次数，范围 1–20）、`daily_return`（daily 时每人在活动期间回访的天数占比，默认 0.5）、`seed`（默认 42，结果可复现）。
- 到达方式：用户的首次到达时间在活动 `time_window` 内均匀分布（用 seed 生成）；daily 时，每个用户在之后的每一天以 `daily_return` 的概率回访并再次尝试。所有参与按时间排序后依次执行规则。
- 性能：10000 用户 × 3 次 在普通笔记本上 < 1.5 秒（只用标准库 `random`）。

## 5. 输出（`run()` 返回的 dict，同时是接口 JSON）
```json
{
  "params": {"participants":10000,"draws_per_user":3,"daily_return":0.5,"seed":42,"share_bonus_counted":false},
  "totals": {"attempts":30000,"wins":5400,"nominal_win_rate":0.32,"actual_win_rate":0.18,
             "reasons":{"win":5400,"miss":20400,"win_limit":2600,"sold_out":1600}},
  "tiers": [{"prize_id":"T1_COUPON_50","stock_total":100,"issued":100,"sell_through":1.0,
             "sold_out_at":"2026-12-03T14:20:00-05:00","sold_out_at_pct":0.07,
             "cost":{"currency":"USD","amount":5000}}],
  "cost_by_currency": {"USD": 17000},
  "points_issued": 125000,
  "curve": {"t":["ISO 时间 × 25 个采样点"], "remaining":{"T1_COUPON_50":[100, "..."]}},
  "warnings": [{"level":"high","code":"early_sellout","prize_id":"T1_COUPON_50","message":"头奖在活动进行到 7% 时（12 月 3 日 14:20）就发完了，之后 93% 的时间里用户都抽不到。"}]
}
```
成本口径：`coupon` / `product` 按 `reward.value × issued`，按 `reward.currency` 分别加总；`points` 单独加总为 `points_issued`；`free_shipping` / `gift` 只计数量，不估金额（在卡片里注明"未计入金额"）。

## 6. 风险提示规则（`warnings`，中文，带具体数字和日期；没有就给一条 level=ok 的"未发现明显风险"）
| code | 条件 | level |
|---|---|---|
| early_sellout | 某档在活动进行到 < 50% 时发完 | high（< 20%）/ medium |
| leftover | 某档到结束仍剩 > 50% 库存 | medium |
| win_rate_gap | 实际中奖率 < 标称中奖率的 70% | high |
| win_limit_heavy | `win_limit` 占全部抽中档位的 > 20% | medium |
| none_left | 活动最后 25% 时间里所有档都已发完 | high |

## 7. 接口
`POST /ops/api/dryrun`，body：`{"config": {...}, "participants": 10000, "draws_per_user": 3, "daily_return": 0.5, "seed": 42}`
- 先用现有 `configlib.validate(config)` 校验，有错误返回 400 `{"error":"invalid_config","issues":[...]}`。
- 参数越界时夹到范围内，不报错。
- 与现有 ops 接口相同的鉴权方式（若设置了 `O4_OPS_TOKEN`）。
- **不得**调用 `engine.draw`、不得写数据库或 `runtime/` 下任何文件。

## 8. 运营台界面（`web/ops.html`）
放在草稿审核区"发布"按钮的上方，标题"上线前预演"，副标题"用同一套发奖规则模拟用户参与，不写入任何数据"。
- 一行输入：模拟用户数（默认 10000）、每人尝试次数（默认取草稿的 per_user_draws）、daily 时显示"回访比例"；按钮"开始预演"（进行中显示"预演中…"并禁用）。
- 结果区：
  1. 四个数字块：实际中奖率（旁边小字标称中奖率）、发出奖品总数、预计成本（按币种，如 "USD 17,000"）、积分发放。
  2. 库存消耗曲线：内联 SVG 折线图，横轴活动时间（显示开始/中间/结束日期），纵轴剩余库存百分比，每档一条线，颜色用该档 `display.color`；发完的点画一个小圆点并标注日期。不用任何图表库。宽度自适应，手机宽度下也能看。
  3. 每档一行的表格：奖品名、库存、发出、发完时间（未发完显示"未发完，剩 x%"）、成本。
  4. 风险提示：high 用现有的错误色横幅，medium 用警告色，ok 用中性色。
- 草稿 JSON 被修改后，旧的预演结果显示"草稿已改动，请重新预演"。
- 所有数字用千分位；日期按活动时区显示。

## 9. 验收（全部通过才算完成）
1. `python tools/test_dryrun.py` 通过，至少包含：
   - 确定性用例：单档 probability=1.0、stock=100、300 人各 1 次 → issued=100，reasons.sold_out=200，sold_out_at_pct 约 1/3（误差 ±0.05）。
   - 中奖上限用例：probability=1.0、stock 充足、per_user_draws=3、per_user_wins=1 → 每人恰好中 1 次，win_limit = 2 × 人数。
   - daily 用例：daily 重置时总尝试次数 > 非 daily 的同参数结果。
   - 与真实引擎对照：用 `o4.engine` 在临时 SQLite 上（时间窗口覆盖现在）跑同一个"probability=1.0、stock=50、80 人各 1 次"的配置，issued 与 dryrun 相同（都是 50）。
   - 同一 seed 两次运行结果完全一致；10000×3 耗时 < 1.5 秒。
   - 运行前后 `runtime/` 目录与数据库文件的修改时间不变（无副作用）。
2. 用 `data/demo_activity.json` 手动调一次接口，返回 200，tiers 与配置一致，warnings 非空。
3. 打开运营台，生成/载入一个草稿 → 预演 → 卡片正常显示；375px 宽度下不溢出；浏览器控制台无报错。
4. 现有功能不受影响：`git diff master -- submission/src/o4/engine.py` 为空；运营台原有按钮行为不变。（官方 checker 回归由 Claude 审核时跑。）

## 10. 不要做
- 不要做"根据预演结果自动改配置"（以后可能做成 AI 建议，但不在本任务）。
- 不要改发奖引擎来"复用"逻辑；预演是独立实现，靠测试保证一致。
