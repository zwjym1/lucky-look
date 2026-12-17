# -*- coding: utf-8 -*-
"""离线自测：用"模拟的模型输出"检验流水线里程序负责的部分（补全、换算、校验、差异、拦截）。

注意：这里的模型输出是手写的测试夹具，只用来测程序逻辑；评测输出 eval_outputs/ 必须用 tools/run_eval.py
调用真实模型生成，生成日志里记录的是真实模型的原始输出。
运行：python3 tests/test_pipeline_offline.py data/inputs.json
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from o4 import configlib as C  # noqa: E402
from o4.ai import llm, pipeline  # noqa: E402

os.environ.setdefault("O4_LLM_BASE_URL", "http://offline.invalid")
os.environ.setdefault("O4_LLM_API_KEY", "offline-test")
os.environ.setdefault("O4_LLM_MODEL", "offline-fixture")

PARSE = {
    "G01": {"sites": ["MENA"], "festival": "年末大促", "gameplay": "wheel", "locales": ["ar", "en"], "start_date": "2026-11-20", "end_date": "2026-12-05",
            "per_user_draws": 3, "reset_period": "none", "per_user_wins": 1, "tier_count": 4, "tiers_order": "explicit",
            "tiers": [{"type": "coupon", "value": 50, "currency": "USD"}, {"type": "coupon", "value": 15, "currency": "USD"},
                      {"type": "free_shipping", "value": 1}, {"type": "points", "value": 100}], "gameplay_rules": {}, "problems": []},
    "G02": {"sites": ["JP"], "festival": "双 12", "gameplay": "checkin", "locales": ["ja"], "start_date": "2026-12-06", "end_date": "2026-12-12",
            "per_user_draws": 1, "reset_period": "none", "per_user_wins": None, "tier_count": 2, "tiers_order": "explicit",
            "tiers": [{"type": "product", "value": 1, "currency": "JPY", "stock": 50}, {"type": "points", "value": 500, "stock": 1000}],
            "gameplay_rules": {"checkin_days_required": 7}, "problems": []},
    "G03": {"sites": ["US"], "festival": "黑五", "gameplay": "scratch", "locales": None, "start_date": "2026-11-27", "end_date": "2026-11-30",
            "start_time": "00:00", "timezone": "America/New_York", "per_user_draws": 2, "reset_period": "daily", "per_user_wins": 1,
            "tier_count": 3, "tiers_order": "listed",
            "tiers": [{"type": "coupon", "value": 50, "currency": "USD", "stock": 100}, {"type": "coupon", "value": 10, "currency": "USD", "stock": 500},
                      {"type": "free_shipping", "value": 1, "stock": 2000}], "problems": [
                {"path": "locales", "type": "ambiguous", "message": "需求没有说明语言"}]},
    "G04": {"sites": ["BR"], "festival": "周年庆", "gameplay": "group_buy", "locales": ["pt-BR"], "start_date": "2026-12-01", "end_date": "2026-12-07",
            "timezone": "America/Sao_Paulo", "per_user_draws": 1, "reset_period": None, "per_user_wins": "unlimited", "tier_count": 1,
            "tiers_order": "listed", "tiers": [{"type": "coupon", "value": 100, "currency": "BRL", "stock": 300}],
            "gameplay_rules": {"group_size": 3, "leader_bonus_draws": 1}, "problems": []},
    "G05": {"sites": ["AU"], "festival": "年中清仓", "gameplay": "wheel", "locales": ["en"], "start_date": "2026-06-15", "end_date": "2026-06-21",
            "timezone": "Australia/Sydney", "per_user_draws": 5, "reset_period": "none", "per_user_wins": "unlimited", "tier_count": 2,
            "tiers_order": "listed", "tiers": [{"type": "coupon", "value": 10, "currency": "AUD", "stock": 300},
                                               {"type": "free_shipping", "value": 1, "stock": 1500}], "problems": []},
    "G06": {"sites": ["GB"], "festival": "新年倒计时", "gameplay": "assist", "locales": ["en"], "start_date": "2026-12-26", "end_date": "2026-12-31",
            "per_user_draws": 1, "reset_period": "none", "per_user_wins": None, "tiers_order": "listed",
            "tiers": [{"type": "coupon", "value": 20, "currency": "GBP", "stock": 400}], "gameplay_rules": {"invite_required": 3}, "problems": []},
    "G07": {"sites": ["SG"], "festival": "会员日", "gameplay": "quiz", "locales": ["en"], "start_date": "2026-12-08", "end_date": "2026-12-10",
            "per_user_draws": 1, "reset_period": "none", "per_user_wins": "unlimited", "tier_count": 2, "tiers_order": "explicit",
            "tiers": [{"type": "coupon", "value": 30, "currency": "SGD", "stock": 200}, {"type": "free_shipping", "value": 1, "stock": 1000}],
            "gameplay_rules": {"share_bonus_draws": 1}, "custom_rules": {"quiz_questions": 5}, "problems": []},
    "G08": {"sites": ["MX"], "festival": "返校季", "gameplay": "mystery_box", "locales": ["es"], "start_date": "2026-08-10", "end_date": "2026-08-20",
            "per_user_draws": 1, "reset_period": "daily", "per_user_wins": 1, "tier_count": 3, "tiers_order": "explicit",
            "tiers": [{"type": "coupon", "value": 100, "currency": "MXN", "stock": 150}, {"type": "coupon", "value": 30, "currency": "MXN", "stock": 600},
                      {"type": "points", "value": 200, "stock": 3000}], "problems": []},
    "X01": {"sites": ["DE"], "festival": "双 12", "gameplay": "wheel", "start_date": "2026-12-10", "end_date": "2026-12-12", "per_user_draws": 3,
            "tier_count": 3, "tiers_order": "explicit", "tiers": [{"probability": 0.6}, {"probability": 0.3}, {"probability": 0.2}], "problems": []},
    "X02": {"sites": ["CA"], "festival": "黑五", "gameplay": "wheel", "locales": ["fr", "en"], "per_user_draws": 3, "tiers": [], "problems": []},
}
MODIFY = {
    "M01": {"intent": "modify", "add": [{"path": "tiers[0].stock_total", "delta": 30}]},
    "M02": {"intent": "modify", "set": [{"path": "limits.per_user_draws", "value": 2}]},
    "M03": {"intent": "reuse", "target_site": "SA", "currency": "SAR", "locales": ["ar", "en"]},
    "M04": {"intent": "reuse", "target_site": "IE", "currency": "EUR", "start_date": "2026-12-01", "end_date": "2026-12-07",
            "timezone": "Europe/Dublin", "festival": "年末大促"},
}


def fake_copy(user):
    facts = json.loads(user.split("JSON):\n", 1)[1].rsplit("\nOutput:", 1)[0])
    out = {"copy": {}, "no_prize": {}, "tier_names": {}, "theme": {"style": "test", "primary": "#123456", "secondary": "#ABCDEF",
                                                                      "background": "#FFFFFF", "text": "#111111"}}
    for l in facts["locales"]:
        out["copy"][l] = {"title": "[%s] %s fitting room" % (l, facts["festival"]), "subtitle": "pull the curtain", "cta": "go",
                          "share_text": "come play", "rules": facts["rules_en"]}
        out["no_prize"][l] = "[%s] not this time" % l
    for t in facts["tiers"]:
        out["tier_names"][t["prize_id"]] = {l: "[%s] %s" % (l, t["reward"]) for l in facts["locales"]}
    return out


CURRENT = {}


def fake_chat(system, user, recorder, purpose, temperature=0.0, max_tokens=4000):
    if purpose == "parse":
        obj = CURRENT["parse"]
    elif purpose == "modify":
        obj = CURRENT["modify"]
    elif purpose.startswith("copy"):
        obj = fake_copy(user)
    else:
        req = json.loads(user)
        obj = {"rules": {l: req["rules_en"] for l in req["locales"]}}
    raw = json.dumps(obj, ensure_ascii=False)
    recorder.add("2026-12-06T00:00:00+08:00", "offline-fixture", raw, purpose)
    return obj, raw


llm.chat_json = fake_chat
pipeline.llm.chat_json = fake_chat

INPUTS = {r["task_id"]: r for r in json.load(open(os.path.join(HERE, "..", "..", "..", "inputs.json"), encoding="utf-8"))} \
    if os.path.exists(os.path.join(HERE, "..", "..", "..", "inputs.json")) else None

EXPECT = {
    "G01": dict(gameplay="wheel", region="MENA", locales={"ar", "en"}, dates=("11-20", "12-05"), pud=3, puw=1, rp="none",
                tiers=[("coupon", 50, "USD"), ("coupon", 15, "USD"), ("free_shipping", None, None), ("points", 100, None)]),
    "G02": dict(gameplay="checkin", region="JP", locales={"ja"}, dates=("12-06", "12-12"), pud=1, rp="none",
                tiers=[("product", 1, "JPY", 50), ("points", 500, None, 1000)], rules={"checkin_days_required": 7}),
    "G03": dict(gameplay="scratch", region="US", dates=("11-27", "11-30"), tz="America/New_York", pud=2, puw=1, rp="daily",
                tiers=[("coupon", 50, "USD", 100), ("coupon", 10, "USD", 500), ("free_shipping", None, None, 2000)]),
    "G04": dict(gameplay="group_buy", region="BR", locales={"pt"}, dates=("12-01", "12-07"), tz="America/Sao_Paulo", pud=1, puw=None,
                tiers=[("coupon", 100, "BRL", 300)], rules={"group_size": 3, "leader_bonus_draws": 1}),
    "G05": dict(gameplay="wheel", region="AU", locales={"en"}, dates=("06-15", "06-21"), tz="Australia/Sydney", pud=5, puw=None, rp="none",
                tiers=[("coupon", 10, "AUD", 300), ("free_shipping", None, None, 1500)]),
    "G06": dict(gameplay="assist", region="GB", locales={"en"}, dates=("12-26", "12-31"), pud=1, rp="none",
                tiers=[("coupon", 20, "GBP", 400)], rules={"invite_required": 3}),
    "G07": dict(gameplay="quiz", region="SG", locales={"en"}, dates=("12-08", "12-10"), pud=1, puw=None, rp="none",
                tiers=[("coupon", 30, "SGD", 200), ("free_shipping", None, None, 1000)], rules={"share_bonus_draws": 1}),
    "G08": dict(gameplay="mystery_box", region="MX", locales={"es"}, dates=("08-10", "08-20"), pud=1, puw=1, rp="daily",
                tiers=[("coupon", 100, "MXN", 150), ("coupon", 30, "MXN", 600), ("points", 200, None, 3000)]),
}


def check_g(tid, cfg):
    e, bad = EXPECT[tid], []
    if cfg["gameplay"] != e["gameplay"]:
        bad.append("gameplay")
    if cfg["region"] != e["region"]:
        bad.append("region")
    if "locales" in e and {l.split("-")[0] for l in cfg["locales"]} != e["locales"]:
        bad.append("locales %s" % cfg["locales"])
    s, en = C.parse_iso(cfg["time_window"]["start"]), C.parse_iso(cfg["time_window"]["end"])
    if (s.strftime("%m-%d"), en.strftime("%m-%d")) != e["dates"]:
        bad.append("dates %s %s" % (s, en))
    if "tz" in e and cfg["time_window"]["timezone"] != e["tz"]:
        bad.append("tz")
    lim = cfg["limits"]
    if lim["per_user_draws"] != e["pud"]:
        bad.append("pud")
    if "puw" in e and lim["per_user_wins"] != e["puw"]:
        bad.append("puw %s" % lim["per_user_wins"])
    if "rp" in e and lim["reset_period"] != e["rp"]:
        bad.append("rp")
    if len(cfg["tiers"]) != len(e["tiers"]):
        bad.append("tier count")
    for i, x in enumerate(e["tiers"]):
        t = cfg["tiers"][i]
        if t["reward"]["type"] != x[0] or (x[1] is not None and t["reward"]["value"] != x[1]) or t["reward"].get("currency") != x[2]:
            bad.append("tier%d %s" % (i, t["reward"]))
        if len(x) > 3 and t["stock_total"] != x[3]:
            bad.append("tier%d stock" % i)
    for k, v in (e.get("rules") or {}).items():
        if cfg["gameplay_rules"].get(k) != v:
            bad.append("rule %s" % k)
    # 补全声明不能与明说信息同路径
    paths = [a["path"] for a in cfg["assumptions"]]
    for p in ("limits.per_user_draws",) + (("limits.per_user_wins",) if "puw" in e else ()) + (("limits.reset_period",) if "rp" in e else ()):
        if p in paths:
            bad.append("assumption 抵扣 %s" % p)
    if "tz" in e and "time_window.timezone" in paths:
        bad.append("assumption 抵扣 timezone")
    v = C.validate(cfg)
    if v["errors"]:
        bad.append("validate %s" % v["errors"])
    return bad


def main():
    inputs = {r["task_id"]: r for r in json.load(open(sys.argv[1], encoding="utf-8"))}
    outs, fails = {}, 0
    for tid in ["G01", "G02", "G03", "G04", "G05", "G06", "G07", "G08", "X01", "X02"]:
        CURRENT["parse"] = PARSE[tid]
        res = pipeline.generate(inputs[tid]["input_text"])
        outs[tid] = res
        if tid.startswith("G"):
            bad = check_g(tid, res["config"]) if res["config"] else ["status %s %s" % (res["status"], res["issues"])]
            print(tid, res["status"], "OK" if not bad else bad, "| assumptions:", [a["path"] for a in (res["config"] or {}).get("assumptions", [])])
            fails += bool(bad)
        else:
            print(tid, res["status"], [(i["path"], i["type"]) for i in res["issues"]], res["questions"][:2])
            fails += res["status"] not in ("blocked", "clarification_required")
    for tid in ["M01", "M02", "M03", "M04"]:
        CURRENT["modify"] = MODIFY[tid]
        base = outs[inputs[tid]["base_task"]]["config"]
        res = pipeline.modify(inputs[tid]["input_text"], base)
        scored = [c["path"] for c in res["changes"] if pipeline.is_scored_path(c["path"])]
        print(tid, res["status"], scored, res["validation"]["errors"])
        if tid == "M03":
            cfg = res["config"]
            print("   M03 region/currency/tz:", cfg["region"], [t["reward"].get("currency") for t in cfg["tiers"]], cfg["time_window"])
        if tid == "M04":
            cfg = res["config"]
            print("   M04:", cfg["region"], cfg["time_window"], cfg["locales"], [a["path"] for a in cfg["assumptions"]])
    print("FAILS:", fails)


if __name__ == "__main__":
    main()
