# 搭出好运 / Lucky Look · 启动说明

## 运行环境
- Python 3.9 或更高版本。**只用标准库，没有第三方依赖**，不需要 `pip install`。
- 数据库是 SQLite，首次启动自动创建在 `runtime/o4.sqlite3`。

## 启动（在本目录 `src/` 下）
```
python3 server.py --port 8000
```
Windows 可以双击 `start_server.bat`，macOS / Linux 可以运行 `sh start_server.sh`。启动后：
- 消费者页：http://127.0.0.1:8000/play
- 运营台：http://127.0.0.1:8000/ops
- 统一接口：`POST /api/draw`、`GET /api/stats`、`POST /api/reset`

数据库里没有生效的活动时，会自动加载 `data/demo_activity.json`（checker 报告所用配置）。加 `--fresh` 会清空数据库重新开始。

## 环境变量（都可以不设）
| 变量名 | 作用 |
|---|---|
| `O4_LLM_API_KEY` | 大模型密钥，用于运营台"一句话生成 / 修改"和 AI 点评。**不设也能完整抽奖**，只是一句话生成不可用，AI 点评改用模板 |
| `O4_LLM_BASE_URL`、`O4_LLM_MODEL` | OpenAI 兼容服务地址和模型名，作品使用阿里云百炼的 `deepseek-v4.1-flash-1017` |
| `O4_RESET_TOKEN` | 设置后 `/api/reset` 必须带请求头 `X-Reset-Token`（默认不启用） |
| `O4_OPS_TOKEN` | 设置后运营接口必须带请求头 `X-Ops-Token`（默认不启用） |

## 复跑 checker
```
python3 server.py --port 8000 --fresh
python3 <官方>/checker.py --base-url http://127.0.0.1:8000 --config data/demo_activity.json
```

## 其他工具
- `python3 tools/run_eval.py --inputs data/inputs.json --out ..`：用真实大模型重新生成 `eval_outputs/` 和 `ai_log/`（需要密钥）。
- `python3 tools/snapshot_inprogress.py --inputs data/inputs.json --out .. --base-url http://127.0.0.1:8000`：生成进行中修改的统计快照。
- `python3 tools/test_dryrun.py`、`python3 tests/test_pipeline_offline.py data/inputs.json`：离线测试，不需要密钥（后者用本地假模型服务跑完整流水线）。
- `tools/build_assets.py`：离线素材构建（需要 Pillow 和 numpy，只在制作素材时使用，服务运行不需要）。
