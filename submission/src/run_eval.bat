@echo off
chcp 65001 >nul
REM 用 DeepSeek 真实处理 14 条评测需求，写出 ..\eval_outputs\ 与 ..\ai_log\
REM 用法：先 set O4_LLM_API_KEY=你的密钥 ，再双击或在命令行运行本文件；可加参数 --only G01
cd /d "%~dp0"
if "%O4_LLM_API_KEY%"=="" if "%DEEPSEEK_API_KEY%"=="" (
  echo 请先设置环境变量：set O4_LLM_API_KEY=你的DeepSeek密钥
  exit /b 1
)
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
%PY% tools\run_eval.py --inputs data\inputs.json --out .. %*
