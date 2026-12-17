# -*- coding: utf-8 -*-
"""仅供离线联调：一个假的 OpenAI 兼容 /chat/completions 服务，返回 tests/test_pipeline_offline.py 里的测试夹具。

用它跑出的结果模型名是 offline-fixture，只能用来检查流程和格式，绝不能作为评测输出提交。
  python3 tests/fake_llm_server.py 9009 path/to/inputs.json
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_pipeline_offline as T  # noqa: E402

ROWS = json.load(open(sys.argv[2], encoding="utf-8"))


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8"))
        system, user = body["messages"][0]["content"], body["messages"][1]["content"]
        if "需求解析器" in system:
            text = user.rsplit("需求：", 1)[1].rsplit("\n输出：", 1)[0]
            tid = next(r["task_id"] for r in ROWS if r["input_text"] == text)
            obj = T.PARSE[tid]
        elif "修改/复用" in system:
            text = user.rsplit("运营的一句话：", 1)[1].rsplit("\n输出：", 1)[0]
            tid = next(r["task_id"] for r in ROWS if r["input_text"] == text)
            obj = T.MODIFY[tid]
        elif "Lucky Fitting Room" in system:
            obj = T.fake_copy(user)
        else:
            req = json.loads(user)
            obj = {"rules": {l: req["rules_en"] for l in req["locales"]}}
        out = json.dumps({"model": "offline-fixture", "choices": [{"message": {"content": json.dumps(obj, ensure_ascii=False)}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
