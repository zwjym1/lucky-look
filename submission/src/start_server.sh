#!/usr/bin/env sh
# 一键启动（macOS / Linux）。可选：export O4_LLM_API_KEY=你的DeepSeek密钥
cd "$(dirname "$0")" && exec python3 server.py --port 8000 "$@"
