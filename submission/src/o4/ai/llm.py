# -*- coding: utf-8 -*-
"""OpenAI 兼容的 Chat Completions 客户端（只用标准库 urllib）。

适用于任何提供 /chat/completions 的服务（DeepSeek、通义千问兼容模式、Kimi、智谱、OpenAI 等）。
环境变量（默认按 DeepSeek 配置，只需设置密钥）：
  O4_LLM_API_KEY   密钥，只从环境变量读取，不写进任何文件或日志（也可用 DEEPSEEK_API_KEY）
  O4_LLM_BASE_URL  默认 https://api.deepseek.com（不含 /chat/completions）
  O4_LLM_MODEL     默认 deepseek-chat
  O4_LLM_JSON_MODE 默认 1：请求 response_format=json_object；服务不支持时设为 0
  O4_LLM_TIMEOUT   单次调用超时秒数，默认 90
"""
import json
import os
import re
import socket
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone


class LLMUnavailable(Exception):
    pass


DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"


def _key():
    return os.environ.get("O4_LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")


def model_name():
    return os.environ.get("O4_LLM_MODEL") or DEFAULT_MODEL


def configured():
    return bool(_key())


def _now_local():
    return datetime.now(timezone.utc).astimezone().replace(microsecond=0).isoformat()


class Recorder(object):
    """记录一条需求处理过程中的每一次模型调用（写进生成日志 ai_log）。"""

    def __init__(self):
        self.calls = []

    def add(self, called_at, model, raw, purpose):
        self.calls.append({"called_at": called_at, "model": model, "raw_output": raw, "purpose": purpose})


def chat_json(system, user, recorder, purpose, temperature=0.0, max_tokens=4000, timeout=None, retries=3):
    """调用模型并解析 JSON；返回 (dict, raw_text)。失败抛 LLMUnavailable 或 ValueError。"""
    if not configured():
        raise LLMUnavailable("未配置大模型：请设置环境变量 O4_LLM_API_KEY（DeepSeek 密钥）")
    base = (os.environ.get("O4_LLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"
    model = model_name()
    body = {"model": model, "temperature": temperature, "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    if os.environ.get("O4_LLM_JSON_MODE", "1") != "0":
        body["response_format"] = {"type": "json_object"}
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    timeout = float(timeout or os.environ.get("O4_LLM_TIMEOUT", "90"))
    last = None
    for attempt in range(retries):
        called_at = _now_local()
        req = urllib.request.Request(url, data=data, method="POST", headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + _key()})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            raw = payload["choices"][0]["message"]["content"] or ""
            used_model = payload.get("model") or model
            recorder.add(called_at, used_model, raw, purpose)
            return extract_json(raw), raw
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            last = "HTTP %s: %s" % (e.code, detail)
            if e.code in (400, 401, 403, 404):
                break
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
            last = "%s: %s" % (type(e).__name__, e)
        except (KeyError, IndexError, ValueError) as e:
            last = "响应格式异常：%s" % e
        time.sleep(1.5 * (attempt + 1))
    raise LLMUnavailable("大模型调用失败：%s" % last)


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


def extract_json(text):
    """从模型输出中取出第一个 JSON 对象（容忍 ```json 围栏和前后说明文字）。"""
    t = text.strip()
    m = _FENCE.search(t)
    if m:
        t = m.group(1).strip()
    try:
        obj = json.loads(t)
        if isinstance(obj, dict):
            return obj
    except ValueError:
        pass
    start = t.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(t)):
            ch = t[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(t[start:i + 1])
                        if isinstance(obj, dict):
                            return obj
                    except ValueError:
                        break
        start = t.find("{", start + 1)
    raise ValueError("模型输出里没有可解析的 JSON 对象")
