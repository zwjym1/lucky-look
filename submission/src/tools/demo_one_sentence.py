# -*- coding: utf-8 -*-
"""一句话端到端实拍：在真实运营台界面输入一句话 → 真实大模型生成草稿 → 确认生效 → 打开消费者页（阿语 / 英语）截图。

  python tools/demo_one_sentence.py ["一句话需求"]

需要环境变量 O4_LLM_API_KEY（脚本不读取、不打印它的值，只是让子进程继承）和 Playwright。
截图与生成结果写到 ../demo_one_sentence/（不在 screenshots/ 里，不影响证据截图）。
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import Error, sync_playwright

SRC = Path(__file__).resolve().parents[1]
OUT = SRC.parent / "demo_one_sentence"
PORT = 8125
BASE = "http://127.0.0.1:%d" % PORT
TEXT = sys.argv[1] if len(sys.argv) > 1 else \
    "阿联酋站年末周末大促，阿语和英语双语，12月12日到12月14日，每人每天3次，头奖100迪拉姆券50张，再加20%概率的免邮"


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=10) as r:
        return json.loads(r.read())


def launch(chromium):
    try:
        return chromium.launch()
    except Error as e:
        if "Executable doesn't exist" not in str(e):
            raise
        return chromium.launch(channel="msedge")


def main():
    if not os.environ.get("O4_LLM_API_KEY"):
        sys.exit("需要先设置环境变量 O4_LLM_API_KEY")
    OUT.mkdir(exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="o4demo_")
    srv = subprocess.Popen([sys.executable, "server.py", "--port", str(PORT), "--db", os.path.join(tmp, "demo.sqlite3"), "--fresh"],
                           cwd=SRC, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                get("/api/activity")
                break
            except OSError:
                time.sleep(0.2)
        with sync_playwright() as p:
            b = launch(p.chromium)
            ops = b.new_page(viewport={"width": 1280, "height": 900})
            ops.goto(BASE + "/ops")
            ops.fill("#text", TEXT)
            ops.click("#go")
            ops.wait_for_selector("#draftCard:not([hidden])", timeout=120000)
            ops.wait_for_timeout(800)
            ops.locator("#draftCard").screenshot(path=str(OUT / "1_运营台_一句话生成草稿.png"))
            ops.click("#publish")
            ops.wait_for_function("document.getElementById('publish').textContent.includes('已生效')", timeout=20000)
            ops.wait_for_timeout(500)
            ops.locator("#draftCard").screenshot(path=str(OUT / "2_运营台_确认生效.png"))
            act = get("/api/activity")
            (OUT / "生效的活动.json").write_text(json.dumps(act, ensure_ascii=False, indent=2), encoding="utf-8")
            for ui in ("ar", "en"):
                pg = b.new_page(viewport={"width": 375, "height": 812}, device_scale_factor=2)
                pg.goto("%s/play?ui=%s&uid=demo_%s" % (BASE, ui, ui))
                pg.wait_for_timeout(1500)
                pg.screenshot(path=str(OUT / ("3_消费者页_%s.png" % ui)))
                pg.close()
            b.close()
        print("句子：", TEXT)
        print("生效活动：", act.get("activity_id"), act.get("region"), act.get("locales"), act.get("time_window", {}).get("timezone"))
        print("输出目录：", OUT)
    finally:
        srv.terminate()
        srv.wait(timeout=10)


if __name__ == "__main__":
    main()
