#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""O4 一键小游戏 · 「搭出好运 / Lucky Look」服务入口（只依赖 Python 3.9+ 标准库）

  python3 server.py                       # http://127.0.0.1:8000  消费者页 /play，运营台 /ops
  python3 server.py --port 8000 --fresh   # 清空本地数据库后启动

统一接口：POST /api/draw、GET /api/stats、POST /api/reset（见《执行与评分协议》第 1 节）
附加接口：GET /api/activity、GET /api/me、POST /api/bonus（消费者页使用）
  /api/draw 可选字段 dept=F|M|N（逛女装/男装/全部）：只决定掉落的上装候选分区，不影响奖品与概率；不传 = 全部
运营接口：/ops/api/*（一句话生成、修改、复用、校验、预览、确认生效、版本回滚，见 o4/ops.py）

环境变量（只写变量名，值不进源码）：
  O4_RESET_TOKEN  设置后 /api/reset 必须携带请求头 X-Reset-Token
  O4_OPS_TOKEN    设置后 /ops/api/* 必须携带请求头 X-Ops-Token
  O4_LLM_API_KEY  DeepSeek 密钥（一句话配置与 AI 造型师点评；默认 https://api.deepseek.com，模型 deepseek-chat）
  O4_LLM_BASE_URL / O4_LLM_MODEL   可选，换成其他 OpenAI 兼容服务
大模型不可用时，发奖服务和消费者页照常运行，只有运营台的"一句话生成/修改"会提示 AI 暂不可用。
"""
import argparse
import json
import mimetypes
mimetypes.add_type("image/webp", ".webp")
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from o4 import configlib, engine as engine_mod  # noqa: E402
from o4 import ops as ops_mod  # noqa: E402
from o4 import public  # noqa: E402
from o4.ai import stylist  # noqa: E402
from o4.ai import llm as llm_mod  # noqa: E402

WEB = os.path.join(HERE, "web")
MAX_BODY = 256 * 1024
MAX_USER_ID = 128
MAX_REQUEST_ID = 64
DEFAULT_CONFIG = os.path.join(HERE, "data", "demo_activity.json")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 1024
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "O4FittingRoom/1.0"

    def log_message(self, fmt, *args):
        pass

    # ------------------------------------------------------------------ 工具
    def send_json(self, status, obj, headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path):
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            return self.send_json(404, {"error": "not_found"})
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def read_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None, "Content-Length 不合法"
        if n < 0 or n > MAX_BODY:
            return None, "请求体过大"
        raw = self.rfile.read(n) if n else b""
        try:
            return json.loads(raw.decode("utf-8")), None
        except (UnicodeDecodeError, ValueError):
            return None, "请求体必须是 UTF-8 编码的 JSON"

    # ------------------------------------------------------------------ 路由
    def do_GET(self):
        url = urlparse(self.path)
        p, q = url.path, parse_qs(url.query)
        eng = self.server.engine
        if p == "/api/stats":
            return self.send_json(200, eng.stats())
        if p == "/api/activity":
            return self.send_json(200, public_activity(eng))
        if p == "/api/me":
            uid = (q.get("user_id") or [""])[0]
            if not (1 <= len(uid) <= MAX_USER_ID):
                return self.send_json(400, {"error": "bad_request", "message": "需要 user_id"})
            me = eng.me(uid)
            return self.send_json(200 if me else 403, me or {"error": "no_activity"})
        if p == "/api/look":
            code = (q.get("code") or [""])[0]
            got = eng.look_by_code(code) if 1 <= len(code) <= 32 else None
            return self.send_json(200 if got else 404, got or {"error": "not_found"})
        if p == "/api/leaderboard":
            board = (q.get("board") or ["all"])[0]
            return self.send_json(200, {"entries": eng.leaderboard(10, "today" if board == "today" else "all")})
        if p in ("/", "/play"):
            return self.send_file(os.path.join(WEB, "play.html"))
        if p == "/ops":
            return self.send_file(os.path.join(WEB, "ops.html"))
        if p.startswith("/web/"):
            full = os.path.normpath(os.path.join(WEB, p[len("/web/"):]))
            if not full.startswith(WEB + os.sep):
                return self.send_json(404, {"error": "not_found"})
            return self.send_file(full)
        if p.startswith("/ops/api/"):
            return self.ops("GET", p, q, None)
        return self.send_json(404, {"error": "not_found"})

    def do_POST(self):
        p = urlparse(self.path).path
        body, err = self.read_json()
        eng = self.server.engine
        if p == "/api/draw":
            if err:
                return self.send_json(400, {"error": "bad_request", "message": err})
            uid = body.get("user_id") if isinstance(body, dict) else None
            if not isinstance(uid, str) or not (1 <= len(uid) <= MAX_USER_ID):
                return self.send_json(400, {"error": "bad_request", "message": "user_id 必须是 1–128 个字符的字符串"})
            rid = body.get("request_id")
            if rid is not None and (not isinstance(rid, str) or not (1 <= len(rid) <= MAX_REQUEST_ID)):
                return self.send_json(400, {"error": "bad_request", "message": "request_id 必须是 1–64 个字符的字符串"})
            fault = self.server.take_fault()
            if fault == "before":
                return self.send_json(503, {"error": "service_unavailable", "message": "演示：服务暂时不可用（未处理本次请求）"})
            try:
                dept = body.get("dept")
                status, obj = eng.draw(uid, rid, dept if dept in ("F", "M", "N") else None)
            except Exception:
                return self.send_json(500, {"error": "internal_error"})
            if fault == "after":
                # 演示"已处理但响应丢失"：结果已落库，客户端用同一个 request_id 重试即可拿回真实结果
                return self.send_json(503, {"error": "service_unavailable", "message": "演示：响应在途中丢失"})
            return self.send_json(status, obj)
        if p == "/api/reset":
            token = self.server.reset_token
            if token and self.headers.get("X-Reset-Token") != token:
                return self.send_json(401, {"error": "unauthorized"})
            if err:
                return self.send_json(400, {"error": "bad_request", "message": err})
            try:
                conf = eng.reset(body)
            except ValueError as e:
                return self.send_json(400, {"error": "invalid_config", "message": str(e)})
            self.server.ops.on_reset(body)
            return self.send_json(200, {"ok": True, "activity_id": conf["activity_id"]})
        if p in ("/api/pick", "/api/vote", "/api/stylist"):
            if err or not isinstance(body, dict):
                return self.send_json(400, {"error": "bad_request", "message": err or "需要 JSON 对象"})
            uid = body.get("user_id")
            if not isinstance(uid, str) or not (1 <= len(uid) <= MAX_USER_ID):
                return self.send_json(400, {"error": "bad_request", "message": "需要 user_id"})
            if p == "/api/pick":
                seq, item = body.get("draw_seq"), body.get("item_id")
                if not isinstance(seq, int) or not isinstance(item, str):
                    return self.send_json(400, {"error": "bad_request", "message": "需要 draw_seq 与 item_id"})
                st, obj = eng.pick(uid, seq, item)
                return self.send_json(st, obj)
            if p == "/api/vote":
                code, choice = body.get("code"), body.get("choice")
                if not isinstance(code, str) or not (1 <= len(code) <= 32):
                    return self.send_json(400, {"error": "bad_request", "message": "需要 code"})
                st, obj = eng.vote(code, uid, choice)
                return self.send_json(st, obj)
            me = eng.me(uid)
            look = (me or {}).get("look") or {}
            ids = look.get("A") or []
            if not me or not all(ids) or len(ids) != 3:
                return self.send_json(400, {"error": "look_incomplete", "message": "凑齐三件后才能请造型师点评"})
            loc = body.get("locale") if isinstance(body.get("locale"), str) else "en"
            key = "%s|%s" % ("|".join(ids), loc[:8])
            got = eng.stylist_cache(uid, key)
            if not got:
                got = stylist.review(ids, loc[:8])
                eng.stylist_cache(uid, key, got)
            return self.send_json(200, got)
        if p == "/api/bonus":
            if err or not isinstance(body, dict):
                return self.send_json(400, {"error": "bad_request", "message": err or "需要 JSON 对象"})
            uid = body.get("user_id")
            if not isinstance(uid, str) or not (1 <= len(uid) <= MAX_USER_ID):
                return self.send_json(400, {"error": "bad_request", "message": "需要 user_id"})
            st, obj = eng.claim_share_bonus(uid)
            return self.send_json(st, obj)
        if p.startswith("/ops/api/"):
            if err:
                return self.send_json(400, {"error": "bad_request", "message": err})
            return self.ops("POST", p, {}, body)
        return self.send_json(404, {"error": "not_found"})

    def ops(self, method, path, q, body):
        token = self.server.ops_token
        if token and self.headers.get("X-Ops-Token") != token:
            return self.send_json(401, {"error": "unauthorized"})
        try:
            status, obj = self.server.ops.handle(method, path[len("/ops/api/"):], q, body or {})
        except Exception as e:  # 运营接口出错不影响发奖
            return self.send_json(500, {"error": "ops_error", "message": "%s: %s" % (type(e).__name__, e)})
        return self.send_json(status, obj)


def public_activity(eng):
    cfg = eng.live_config
    if not cfg:
        return {"status": "none"}
    return public.build(cfg, eng.tier_issued())


def main():
    ap = argparse.ArgumentParser(description="O4 搭出好运 / Lucky Look 服务")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    ap.add_argument("--db", default=os.environ.get("O4_DB", os.path.join(HERE, "runtime", "o4.sqlite3")))
    ap.add_argument("--config", default=DEFAULT_CONFIG, help="数据库里没有生效活动时加载的配置")
    ap.add_argument("--fresh", action="store_true", help="启动前清空本地数据库")
    a = ap.parse_args()
    os.makedirs(os.path.dirname(os.path.abspath(a.db)), exist_ok=True)
    if a.fresh:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(a.db + suffix)
            except OSError:
                pass
    eng = engine_mod.Engine(a.db)
    srv = Server((a.host, a.port), Handler)
    srv.engine = eng
    srv.reset_token = os.environ.get("O4_RESET_TOKEN") or None
    srv.ops_token = os.environ.get("O4_OPS_TOKEN") or None
    srv.ops = ops_mod.Ops(eng, os.path.dirname(os.path.abspath(a.db)))
    fault = {"mode": None, "left": 0}
    flock = threading.Lock()

    def take_fault():
        with flock:
            if fault["left"] > 0:
                fault["left"] -= 1
                return fault["mode"]
        return None

    def set_fault(mode, count):
        with flock:
            fault["mode"], fault["left"] = mode, count

    srv.take_fault = take_fault
    srv.ops.set_fault = set_fault
    if eng.live is None:
        with open(a.config, encoding="utf-8") as f:
            cfg = json.load(f)
        srv.ops.bootstrap(cfg)
    print("搭出好运 / Lucky Look 已启动：http://%s:%d/play   运营台：http://%s:%d/ops   当前活动：%s" % (
        a.host, a.port, a.host, a.port, eng.live["activity_id"]))
    print("reset token：%s   大模型：%s" % ("已启用" if srv.reset_token else "未启用",
                                       (llm_mod.model_name() if llm_mod.configured() else "未配置密钥（一句话生成与 AI 点评不可用，发奖不受影响）")))
    sys.stdout.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
