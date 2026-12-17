#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""为"活动进行中"的修改（如 M02）采集修改前后的 /api/stats 快照（《执行与评分协议》第 5 节）。

前提：服务已启动（python3 server.py），eval_outputs/ 已由 tools/run_eval.py 生成。
  python3 tools/snapshot_inprogress.py --inputs ../../06_需求评测集/inputs.json --out .. [--base-url http://127.0.0.1:8000]

步骤：
 1. 用 base_task 的配置启动活动（time_window 临时换成覆盖当前时间的窗口，其他字段不变），清空这场活动的数据；
 2. 通过真实的 POST /api/draw 发起至少 100 次成功参与；
 3. GET /api/stats → stats_snapshots/<task>_before.json；
 4. 用本系统执行这条修改：把系统生成的修改后配置（eval_outputs/<task>.json，同样临时换窗口）作为草稿导入，
    经程序校验后 publish —— 同一个 activity_id，进行中修改，不重启、不调用 /api/reset，中间不再发起参与；
 5. GET /api/stats → stats_snapshots/<task>_after.json；并打印同一用户修改前后的已用次数与剩余次数。
"""
import argparse
import copy
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from o4 import configlib as C  # noqa: E402


def call(base, method, path, body=None, headers=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers=dict({"Content-Type": "application/json"}, **(headers or {})))
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8") or "{}")


def temp_window(cfg):
    tz = C.zone(cfg["time_window"]["timezone"])
    now = datetime.now(timezone.utc)
    out = copy.deepcopy(cfg)
    out["time_window"]["start"] = (now - timedelta(hours=1)).astimezone(tz).replace(microsecond=0).isoformat()
    out["time_window"]["end"] = (now + timedelta(days=2)).astimezone(tz).replace(microsecond=0).isoformat()
    return out


def taken_at():
    return datetime.now(timezone.utc).astimezone().replace(microsecond=0).isoformat()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inputs", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--users", type=int, default=120)
    a = ap.parse_args()
    base = a.base_url.rstrip("/")
    rh = {"X-Reset-Token": os.environ["O4_RESET_TOKEN"]} if os.environ.get("O4_RESET_TOKEN") else {}
    oh = {"X-Ops-Token": os.environ["O4_OPS_TOKEN"]} if os.environ.get("O4_OPS_TOKEN") else {}
    rows = json.load(open(a.inputs, encoding="utf-8"))
    for row in rows:
        if not row.get("in_progress"):
            continue
        tid = row["task_id"]
        base_cfg = json.load(open(os.path.join(a.out, "eval_outputs", row["base_task"] + ".json"), encoding="utf-8"))["config"]
        mod_cfg = json.load(open(os.path.join(a.out, "eval_outputs", tid + ".json"), encoding="utf-8"))["config"]
        if not base_cfg or not mod_cfg:
            print("%s：基准或修改后配置缺失，跳过" % tid)
            continue
        start_cfg = temp_window(base_cfg)
        st, r = call(base, "POST", "/api/reset", start_cfg, rh)
        assert st == 200, (st, r)
        per = base_cfg["limits"]["per_user_draws"]
        ok = 0
        for i in range(a.users):
            for _ in range(per):
                s, _ = call(base, "POST", "/api/draw", {"user_id": "snap_%s_u%04d" % (tid.lower(), i)})
                ok += s == 200
        probe = "snap_%s_u0000" % tid.lower()
        me_before = call(base, "GET", "/api/me?user_id=" + probe)[1]
        st, before = call(base, "GET", "/api/stats")
        snap_dir = os.path.join(a.out, "stats_snapshots")
        os.makedirs(snap_dir, exist_ok=True)
        json.dump({"task_id": tid, "taken_at": taken_at(), "stats": before},
                  open(os.path.join(snap_dir, tid + "_before.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        live_mod = temp_window(mod_cfg)
        live_mod["time_window"] = start_cfg["time_window"]
        st, d = call(base, "POST", "/ops/api/import", {"config": live_mod, "as_modification": True,
                                                       "note": "%s：%s" % (tid, row["input_text"])}, oh)
        assert st == 200, (st, d)
        st, p = call(base, "POST", "/ops/api/publish", {"draft_id": d["draft_id"]}, oh)
        assert st == 200 and p.get("mode") == "updated_in_place", (st, p)
        st, after = call(base, "GET", "/api/stats")
        json.dump({"task_id": tid, "taken_at": taken_at(), "stats": after},
                  open(os.path.join(snap_dir, tid + "_after.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        me_after = call(base, "GET", "/api/me?user_id=" + probe)[1]
        print("%s：成功参与 %d 次；before total_draws=%s unique_users=%s；after total_draws=%s unique_users=%s" % (
            tid, ok, before["total_draws"], before["unique_users"], after["total_draws"], after["unique_users"]))
        print("   用户 %s：修改前 已参与 %s 次 / 剩余 %s；修改后 已参与 %s 次 / 剩余 %s（按新上限计算）" % (
            probe, me_before["draws_total"], me_before["remaining_chances"], me_after["draws_total"], me_after["remaining_chances"]))
        print("   修改差异：%s" % [c["path"] for c in d.get("changes", []) if not c["path"].startswith("time_window")])


if __name__ == "__main__":
    main()
