#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用本系统（真实调用大模型）处理评测需求集，写出 eval_outputs/ 与 ai_log/。

  export O4_LLM_BASE_URL=... O4_LLM_API_KEY=... O4_LLM_MODEL=...
  python3 tools/run_eval.py --inputs ../../06_需求评测集/inputs.json --out ..          # 全部 14 条
  python3 tools/run_eval.py --inputs ... --out .. --only G01                          # 只重跑 G01（依赖它的 M 类会一起重跑）

规则（《执行与评分协议》第 3、4 节）：
- 输出文件内容就是系统产出，manual_edits 为空；日志 calls 里是每次模型调用的原始输出；
- 日志里的 output_sha256 是输出文件写盘后逐字节计算的哈希；
- M 类以 eval_outputs/<base_task>.json 的 config 为基准。
"""
import argparse
import hashlib
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from o4.ai import llm, pipeline  # noqa: E402


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


def run_one(row, out_dir, retries):
    tid, text = row["task_id"], row["input_text"]
    kind = tid[0]
    res = None
    for attempt in range(retries + 1):
        if kind == "M":
            base_path = os.path.join(out_dir, "eval_outputs", row["base_task"] + ".json")
            with open(base_path, encoding="utf-8") as f:
                base = json.load(f).get("config")
            if not base:
                res = {"status": "failed", "config": None, "changes": [], "calls": [],
                       "validation": {"passed": False, "errors": ["基准 %s 没有可用的配置" % row["base_task"]]}}
                break
            res = pipeline.modify(text, base)
        else:
            res = pipeline.generate(text)
        if res["status"] != "failed":
            break
        print("  %s 第 %d 次失败：%s" % (tid, attempt + 1, res["validation"]["errors"]))
        time.sleep(2)

    status = res["status"]
    if kind == "G" and status not in ("generated", "failed", "blocked", "clarification_required"):
        status = "failed"
    out = {"task_id": tid, "input_text": text, "status": status}
    if kind == "M":
        out["base_task"] = row["base_task"]
    # 规则：G/M 类只能是生成/修改/复用或失败；系统判断为不合理或有歧义时如实输出 failed，并在日志里写明原因
    if kind in ("G", "M") and status in ("blocked", "clarification_required"):
        out["status"] = "failed"
        out["config"] = None
    else:
        out["config"] = res.get("config")
    if kind == "M":
        out["changes"] = res.get("changes", []) if out["config"] else []
    if kind == "X":
        if status in ("generated",):
            # 系统没有拦下来：不能输出可生效的配置，按草稿输出
            cfg = res.get("config")
            if cfg:
                cfg["effective"] = False
            out["status"] = "clarification_required"
            out["config"] = cfg
            out["issues"] = [{"path": "", "type": "ambiguous", "message": "系统未识别出问题，需人工确认"}]
            out["questions"] = ["系统未识别出问题，请运营确认这条需求是否可以直接生成"]
        else:
            out["config"] = None
            out["issues"] = res.get("issues", [])
            out["questions"] = res.get("questions", [])
    if kind in ("G", "M") and status in ("blocked", "clarification_required"):
        out["issues"] = res.get("issues", [])
        out["questions"] = res.get("questions", [])
    out["manual_edits"] = []
    out["log_ref"] = "ai_log/%s.json" % tid
    out_rel = "eval_outputs/%s.json" % tid
    out_path = os.path.join(out_dir, out_rel)
    write_json(out_path, out)
    val = res.get("validation") or {}
    log = {"task_id": tid, "input_text": text,
           "calls": [{"called_at": c["called_at"], "model": c["model"], "raw_output": c["raw_output"], "purpose": c.get("purpose")}
                     for c in res.get("calls", [])],
           "validation": {"passed": bool(val.get("passed")), "errors": val.get("errors", []),
                          "warnings": val.get("warnings", []), "cross_checks": val.get("cross_checks", [])},
           "system_status": status,
           "output_file": out_rel, "output_sha256": sha256(out_path)}
    write_json(os.path.join(out_dir, "ai_log", "%s.json" % tid), log)
    print("%s → %s  （模型调用 %d 次，校验%s）" % (tid, out["status"], len(log["calls"]), "通过" if log["validation"]["passed"] else "未通过"))
    if out.get("issues"):
        for i in out["issues"]:
            print("     [%s] %s %s" % (i["type"], i["path"], i["message"]))
    if out.get("changes"):
        print("     改动：%s" % ", ".join(c["path"] for c in out["changes"] if pipeline.is_scored_path(c["path"])))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inputs", required=True, help="06_需求评测集/inputs.json")
    ap.add_argument("--out", required=True, help="submission 目录（写入 eval_outputs/ 与 ai_log/）")
    ap.add_argument("--only", default="", help="逗号分隔的 task_id；依赖它们的 M 类会一起重跑")
    ap.add_argument("--retries", type=int, default=2)
    a = ap.parse_args()
    if not llm.configured():
        sys.exit("请先设置环境变量 O4_LLM_API_KEY（DeepSeek 密钥；只设环境变量，不要写进文件）")
    with open(a.inputs, encoding="utf-8") as f:
        rows = json.load(f)
    only = {x.strip() for x in a.only.split(",") if x.strip()}
    if only:
        only |= {r["task_id"] for r in rows if r["task_id"].startswith("M") and r.get("base_task") in only}
    order = [r for r in rows if r["task_id"][0] in "GX"] + [r for r in rows if r["task_id"][0] == "M"]
    for r in order:
        if only and r["task_id"] not in only:
            continue
        run_one(r, os.path.abspath(a.out), a.retries)
    print("完成。下一步：python3 tools/snapshot_inprogress.py（进行中修改的统计快照），然后运行 submission_check.py 自检。")


if __name__ == "__main__":
    main()
