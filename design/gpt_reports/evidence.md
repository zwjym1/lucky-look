# evidence 证据截图交付报告

## 验收结果

- 在 `submission/src` 运行 `python tools/capture_evidence.py`，退出码 0。重跑得到同一套 28 个截图文件名及 `manifest.json`，其中消费者端中英文各 10 张，运营端 8 张。
- 逐张检查最终 PNG。目标文字、按钮、图片和状态可读。中英文 CX-E11 的 `scrollWidth` 均为 375px。
- 脚本关闭服务前确认 `/api/activity` 的活动 ID 为 `us_yearend_luckylook_2026`，并通过运营接口核对完整配置与 `data/demo_activity.json` 一致。退出后 8090 无监听。
- 模拟采集到第一张图后断言失败，确认已有截图和清单的哈希完全一致，临时服务和目录得到清理。仓库原有的离线流水线测试通过。

改动仅包括采集脚本、截图目录下的 PNG 和清单，以及本报告。

## 消费者端截图

| 文件 | 画面 |
| --- | --- |
| [CX-E01.png](../../submission/screenshots/CX-E01.png) | 英文新用户首屏展示标题、三步、最高奖和可点击的 Draw。 |
| [CX-E01_zh.png](../../submission/screenshots/CX-E01_zh.png) | 中文新用户首屏展示标题、三步、最高奖和可点击的开抽。 |
| [CX-E02.png](../../submission/screenshots/CX-E02.png) | 英文奖品表展示四档名称、单次概率和实时剩余。 |
| [CX-E02_zh.png](../../submission/screenshots/CX-E02_zh.png) | 中文奖品表的四档名称、概率和实时剩余与接口一致。 |
| [CX-E04.png](../../submission/screenshots/CX-E04.png) | 英文必中场景展示 50 USD 券与券包、结账用法。 |
| [CX-E04_zh.png](../../submission/screenshots/CX-E04_zh.png) | 中文必中场景展示 50 USD 优惠券与使用说明。 |
| [CX-E05.png](../../submission/screenshots/CX-E05.png) | 英文未中奖吊牌与二选一面板同时可见。 |
| [CX-E05_zh.png](../../submission/screenshots/CX-E05_zh.png) | 中文未中奖吊牌仍引导玩家二选一完成搭配。 |
| [CX-E06.png](../../submission/screenshots/CX-E06.png) | 英文页面展示机会为 0、开抽按钮禁用和分享加次入口。 |
| [CX-E06_zh.png](../../submission/screenshots/CX-E06_zh.png) | 中文页面展示机会用完和分享 Look 再得一次机会。 |
| [CX-E07_not_started.png](../../submission/screenshots/CX-E07_not_started.png) | 英文页面展示尚未开放、当地开场时间与禁用按钮。 |
| [CX-E07_not_started_zh.png](../../submission/screenshots/CX-E07_not_started_zh.png) | 中文页面展示试衣间还没开门、开放时间与禁用按钮。 |
| [CX-E07_ended.png](../../submission/screenshots/CX-E07_ended.png) | 英文页面展示活动结束、结束时间与禁用按钮。 |
| [CX-E07_ended_zh.png](../../submission/screenshots/CX-E07_ended_zh.png) | 中文页面展示活动已结束、券包保留提示与禁用按钮。 |
| [CX-E08.png](../../submission/screenshots/CX-E08.png) | 英文页面显示首档 Sold out、第二档仍剩 800 份。 |
| [CX-E08_zh.png](../../submission/screenshots/CX-E08_zh.png) | 中文页面显示首档已抢光，第二档仍有库存。 |
| [CX-E11.png](../../submission/screenshots/CX-E11.png) | 英文 375px 页面完成开抽和选衣后，整页可见已选单品及下方各区。 |
| [CX-E11_zh.png](../../submission/screenshots/CX-E11_zh.png) | 中文 375px 页面完成同一流程，整页展示试穿及已选单品。 |
| [CX-E12.png](../../submission/screenshots/CX-E12.png) | 正式 G01 的英文活动文案和真实未中奖结果同时可见。 |
| [CX-E12_zh.png](../../submission/screenshots/CX-E12_zh.png) | G01 的中文界面展示真实未中奖结果，标题和副标题使用中文默认文案。 |

## 运营端截图

| 文件 | 画面 |
| --- | --- |
| [OPS-01_preview.png](../../submission/screenshots/OPS-01_preview.png) | 实际消费者手机框显示「草稿预览，不可参与」。 |
| [OPS-02.png](../../submission/screenshots/OPS-02.png) | 151% 的概率总和触发红色校验，并使确认生效按钮禁用。 |
| [OPS-03.png](../../submission/screenshots/OPS-03.png) | 正式 G02 草稿展示系统补全标记、参数值和补全原因。 |
| [OPS-04.png](../../submission/screenshots/OPS-04.png) | 差异表显示基础机会从 3 改为 5，头奖总库存从 100 改为 130。 |
| [OPS-05_user.png](../../submission/screenshots/OPS-05_user.png) | 修改后同一用户仍已参与 1 次、中奖 1 次，剩余机会由修改前的 2 次变为 4 次，前后记录核对见清单。 |
| [OPS-06_versions.png](../../submission/screenshots/OPS-06_versions.png) | 版本卡展示本次进行中修改的生效版本和旧版本回滚按钮。 |
| [OPS-07.png](../../submission/screenshots/OPS-07.png) | 正式 M03 复用结果展示沙特站、SAR、Asia/Riyadh 和 ar/en。 |
| [OPS-08.png](../../submission/screenshots/OPS-08.png) | 演示草稿的中文规则摘要与服务器返回一致。 |

## 发现的页面问题

- **OPS-02**：校验拦截正确，但消费者预览把无效配置显示为网络故障，仍提供「重试」。截图保留实际状态。
- **CX-E04**：图中玩家已达到中奖上限 1/1，中奖横幅仍提示下一次可能揭出奖品吊牌。
- **CX-E06**：中奖数为 0 时，用完机会的横幅仍显示奖品已保存在券包。
- **CX-E12**：G01 只有阿语和英语文案，中文页面回退到内置标题和副标题。引用 AI 文案证据时应使用英文图。
- **CX-E11**：页面用 CSS 将关闭的选衣面板移出可视区域，浏览器默认跨视口长截图可能把它一起画进去。脚本先在 375×812 下完成并验证交互，再保持宽度 375，仅将取景高度扩至文档高度采集整页。

## 取证口径

- 服务通过 `--fresh` 使用 `runtime/` 下每次独立的临时目录，数据库文件名为 `evidence.sqlite3`。服务器将 `ops_state.json` 放在数据库同级，因此隔离目录也隔离了运营草稿和版本。
- 现有运营台没有离线导入按钮。脚本通过 Playwright 将草稿请求重定向到真实 `/ops/api/import`，页面使用服务器实际返回的草稿。G01 已过活动窗口时，通过真实 window 接口重新开放，保留评测配置的文案和中奖概率。
- 固定用户 ID 和活动条件可复现各证据状态。服务器的真实抽奖、候选单品和时间会使个别画面随重跑变化。
- OPS-01、OPS-05、OPS-06 是视频项的补充静态图。CX-E03、CX-E09、CX-E10 和运营视频项仍按赛题用视频举证。
