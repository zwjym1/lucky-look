# 搭出好运 / Lucky Look

> 运营一句话生成大促小游戏，程序校验、预览确认才上线；顾客抽吊牌顺手挑衣服拼 Look，高并发下零超发。

SHEIN AI 创新挑战赛 · 赛道 A「全球智能运营」· O4 一键小游戏 参赛作品（单人队伍「一诺」）。

![运营台 · 一句话预览](submission/screenshots/OPS-01_preview.png)

## 它解决什么

大促要给很多站点上活动，难点不在"写出配置"，而在**配错一个时区、币种或概率就是事故**。所以：

- **AI 负责听懂，程序负责判断**：一句话 → 模型拆字段 → 程序按站点表补默认值并写明原因 → 校验概率之和、库存、时区日期、币种站点、语言 → 草稿 + 人话规则 + 手机预览 → 运营确认才生效。概率加起来 110% 会被拦下，一句话点了两个站点会被追问。
- **进行中修改安全**：只做字段级操作并给出差异，保留已发放与用户记录，剩余次数按新上限算；可回滚；可复用到其他站点，币种 / 时区 / 语言随站点自动替换。
- **零超发发奖**：一次参与 = 一个 SQLite 写事务（校验次数 → 抽奖 → 条件扣库存 → 记账），请求编号幂等。题包基线"先读后写"，并发下次数上限会失效。
- **玩完不走**：抽吊牌（奖靠运气）→ 二选一挑单品并真实穿到人台上（Look 靠品味）→ 三件凑一套，揭晓搭配分与 AI 点评 → 好友在"你选的 A / 没选的 B"之间投票；每日穿搭主题榜。

## 关键结果

| 指标 | 题包基线 | 本作品 |
|---|---|---|
| 官方 checker 门槛压测（64 线程） | 未通过：385/400 人超次数上限，50 人超中奖上限 | **14 项全过**，零超发、统计一致 |
| 严格概率（10 万次抽奖，±0.5 百分点） | — | 最大偏差 **0.071 百分点** |
| 14 条评测需求（8 生成 / 4 修改 / 2 追问或拦截） | — | **14/14 符合**，5 轮共 70 次计分字段一致 |
| 64 线程压测 | — | 错误率 0.000% · P95 ≈ 60 ms · 吞吐 ≈ 1300 次/秒 |

证据见 [`submission/checker_report.json`](submission/checker_report.json)、[`submission/eval_outputs/`](submission/eval_outputs)、[`submission/ai_log/`](submission/ai_log)，完整说明见 [`submission/方案报告.md`](submission/方案报告.md)（[PDF](submission/方案报告.pdf)）。

## 截图

| 运营台：一句话 + 程序校验预览 | 消费者页：抽吊牌 |
|---|---|
| ![运营台](submission/screenshots/OPS-01_preview.png) | ![抽吊牌](submission/screenshots/CX-E01_zh.png) |

| 搭配揭晓 | 版本与回滚 |
|---|---|
| ![揭晓](submission/screenshots/CX-E06_zh.png) | ![版本](submission/screenshots/OPS-06_versions.png) |

## 技术栈

- **服务端**：Python 3.9+，只用标准库；SQLite 单文件数据库。消费者页 `web/play.html`、运营台 `web/ops.html` 为原生 HTML/CSS/JS，无构建步骤。
- **大模型**：OpenAI 兼容接口（作品使用阿里云百炼 DeepSeek V4.1 Flash）只做意图解析与点评文案；不设密钥时抽奖、消费者页、预览与回滚照常运行，AI 点评改用模板。
- **素材**：9 个人台 × 女装 / 男装 / 中性三类分区，108 张预生成试穿图。

## 本地运行

```bash
cd submission/src
python3 server.py --port 8000          # 首次启动自动建库并加载 demo_activity.json
# 消费者页 http://127.0.0.1:8000/play   运营台 http://127.0.0.1:8000/ops
```

Windows 可双击 `submission/src/start_server.bat`。环境变量（均可不设）：`O4_LLM_API_KEY`、`O4_LLM_BASE_URL`、`O4_LLM_MODEL`、`O4_OPS_TOKEN`、`O4_RESET_TOKEN`，详见 [`submission/src/README.md`](submission/src/README.md)。

## 目录

```
submission/            提交目录
  src/                 源码：server.py + o4/、web/play.html、web/ops.html、web/assets、tools/
  eval_outputs/        14 条评测需求的正式输出（G01–G08 / M01–M04 / X01–X02）
  ai_log/              对应的模型调用日志
  screenshots/         运营台与消费者页验收截图（中 / 英 / 阿）
  stats_snapshots/     进行中修改前后的统计快照
  方案报告.md / .pdf    方案与评测说明
  AI协作记录.md / .pdf   AI 工具使用记录
  作品说明单.md          赛事提交说明
  视频脚本.md            演示视频分镜脚本
design/                设计过程：可点击原型、风格概念图、关键界面参考图、设计规范
```

> 演示视频（3:53 / 1920×1080 / 60 fps）体积 171 MB，超过 GitHub 单文件 100 MB 上限，未纳入仓库；脚本见 [`submission/视频脚本.md`](submission/视频脚本.md)。

## 局限

单实例（扩展需迁到 Redis 原子脚本或行锁数据库）；模型调用通常几秒到半分钟，模型不可用时可手填 JSON，同样校验；试穿图需离线预生成；玩法吸引力尚无真实用户数据。