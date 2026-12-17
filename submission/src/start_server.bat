@echo off
chcp 65001 >nul
REM 一键启动「搭出好运」服务（Windows）。只需要 Python 3.9+，无第三方依赖。
REM 可选：先设置 DeepSeek 密钥，启用一句话配置与 AI 造型师点评：  set O4_LLM_API_KEY=你的密钥
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
%PY% server.py --port 8000 %*
