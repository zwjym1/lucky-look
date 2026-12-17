# -*- coding: utf-8 -*-
"""一句话 → 活动配置 的完整流水线。

  generate(text)          一句话生成；不合理 → blocked；有歧义 → clarification_required
  modify(text, base_cfg)  一句话修改或复用（只改该改的部分，联动项同步，给出差异）

分工：
  模型（PARSE / MODIFY / COPY 三段提示词）只负责"读懂"和"写文案"；
  程序负责站点 → 币种、城市 → IANA 时区 → 偏移、默认值与补全声明、概率与库存自洽、程序校验、防许诺检查、差异计算。
每次模型调用都由 Recorder 记录（调用时间、模型名、原始输出），写进生成日志 ai_log。
"""
import hashlib
import copy as _copy
import json
import math
import re
from datetime import date, datetime, timedelta, timezone

from .. import configlib as C
from . import llm, prompts

# ----------------------------------------------------------------------------- 确定性识别（与模型结果交叉核对）
CN_NUM = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

LANG_WORDS = [("阿拉伯语", "ar"), ("英语", "en"), ("英文", "en"), ("日语", "ja"), ("葡萄牙语", "pt"), ("西班牙语", "es"),
              ("法语", "fr"), ("德语", "de"), ("中文", "zh"), ("韩语", "ko"), ("泰语", "th"), ("印地语", "hi"),
              ("印尼语", "id"), ("意大利语", "it"), ("荷兰语", "nl"), ("波兰语", "pl"), ("瑞典语", "sv"),
              # 运营常用简称
              ("阿语", "ar"), ("西语", "es"), ("葡语", "pt"), ("日文", "ja"), ("韩文", "ko"), ("法文", "fr"), ("德文", "de"),
              ("泰文", "th"), ("意语", "it")]

CITY_TZ = [("纽约", "America/New_York"), ("洛杉矶", "America/Los_Angeles"), ("芝加哥", "America/Chicago"),
           ("圣保罗", "America/Sao_Paulo"), ("悉尼", "Australia/Sydney"), ("墨尔本", "Australia/Melbourne"),
           ("珀斯", "Australia/Perth"), ("都柏林", "Europe/Dublin"), ("伦敦", "Europe/London"), ("巴黎", "Europe/Paris"),
           ("柏林", "Europe/Berlin"), ("马德里", "Europe/Madrid"), ("罗马", "Europe/Rome"), ("阿姆斯特丹", "Europe/Amsterdam"),
           ("华沙", "Europe/Warsaw"), ("斯德哥尔摩", "Europe/Stockholm"), ("东京", "Asia/Tokyo"), ("首尔", "Asia/Seoul"),
           ("曼谷", "Asia/Bangkok"), ("雅加达", "Asia/Jakarta"), ("新德里", "Asia/Kolkata"), ("孟买", "Asia/Kolkata"),
           ("利雅得", "Asia/Riyadh"), ("迪拜", "Asia/Dubai"), ("多伦多", "America/Toronto"), ("温哥华", "America/Vancouver"),
           ("墨西哥城", "America/Mexico_City"), ("新加坡时间", "Asia/Singapore")]

GAMEPLAY_WORDS = [("assist", ("助力",)), ("group_buy", ("拼团", "成团")), ("checkin", ("签到",)),
                  ("quiz", ("测试", "答题", "穿搭题", "问答")), ("calendar", ("日历", "开一格")),
                  ("mystery_box", ("盲盒", "惊喜盒")), ("scratch", ("刮刮卡", "刮卡")), ("wheel", ("转盘",))]

FESTIVAL_EN = {"黑五": "Black Friday", "网一": "Cyber Monday", "双 11": "11.11", "双11": "11.11", "双 12": "12.12",
               "双12": "12.12", "年末大促": "Year-End Sale", "周年庆": "Anniversary", "会员日": "Members' Day",
               "返校季": "Back to School", "年中清仓": "Mid-Year Clearance", "新年倒计时": "New Year Countdown"}
FESTIVAL_DEFAULT = {"黑五": ("11-27", "11-30"), "网一": ("11-30", "11-30"), "双 11": ("11-09", "11-11"),
                    "双 12": ("12-10", "12-12"), "年末大促": ("12-15", "12-31"), "新年倒计时": ("12-25", "12-31"),
                    "返校季": ("08-10", "08-31"), "年中清仓": ("06-15", "06-30"), "会员日": ("12-15", "12-17"),
                    "周年庆": ("12-14", "12-20")}

COUPON_LADDER = {"USD": (50, 15), "EUR": (40, 10), "GBP": (40, 10), "AUD": (60, 15), "CAD": (60, 15), "BRL": (150, 40),
                 "MXN": (500, 100), "JPY": (5000, 1000), "KRW": (50000, 10000), "SAR": (150, 50), "AED": (150, 50),
                 "SGD": (50, 15), "THB": (1000, 300), "IDR": (500000, 100000), "INR": (2000, 500), "PLN": (150, 40),
                 "SEK": (400, 100)}
EST_USERS = 10000          # 未给库存时用于估算库存的预计参与人数
TARGET_WIN_RATE = 0.40     # 只给了库存时的整体中奖率目标


def _cn_int(s):
    if s is None:
        return None
    s = str(s).strip()
    if s.isdigit():
        return int(s)
    if s in CN_NUM:
        return CN_NUM[s]
    return None


def detect_languages(text):
    out = []
    for w, code in LANG_WORDS:
        if w in text and code not in out:
            out.append((text.index(w), code))
    out = sorted(set(out))
    seen, res = set(), []
    for _, c in out:
        if c not in seen:
            seen.add(c)
            res.append(c)
    return res


def detect_timezone(text):
    for city, tz in CITY_TZ:
        if city + "时间" in text or (city == "新加坡时间" and city in text):
            return tz
    return None


def detect_dates(text):
    """所有"M 月 D 日/号"的出现（按顺序）→ [(month, day)]。"""
    return [(int(m), int(d)) for m, d in re.findall(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]", text)]


def detect_gameplay(text):
    found = [g for g, words in GAMEPLAY_WORDS if any(w in text for w in words)]
    return found


_TZ_WORD_SKIP = ("活动", "开始", "结束", "和", "保持", "其余", "其他", "时间")


def explicit_tz_mentioned(text):
    """原文是否写明了城市时间/时区（"活动时间""时间和次数"不算）。"""
    if "时区" in text:
        return True
    for m in re.finditer(r"([\u4e00-\u9fa5]{1,5})时间", text):
        w = m.group(1)
        if not any(w.endswith(x) for x in _TZ_WORD_SKIP):
            return True
    return False


def detect_festival(text):
    for k in sorted(FESTIVAL_EN, key=len, reverse=True):
        if k in text or k.replace(" ", "") in text.replace(" ", ""):
            return k.replace("双11", "双 11").replace("双12", "双 12")
    return None


# ----------------------------------------------------------------------------- 工具
def _today():
    return datetime.now().date().isoformat()


def _round_p(p):
    return float("%.4f" % p)


def _prize_id(i, rw):
    t = rw.get("type")
    v = rw.get("value")
    vs = ("%g" % v).replace(".", "_") if isinstance(v, (int, float)) else "X"
    return {"coupon": "T%d_COUPON_%s" % (i + 1, vs), "product": "T%d_PRODUCT_%s" % (i + 1, vs),
            "points": "T%d_POINTS_%s" % (i + 1, vs), "free_shipping": "T%d_FREESHIP" % (i + 1),
            "gift": "T%d_GIFT" % (i + 1)}.get(t, "T%d_PRIZE" % (i + 1))


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v) if float(v).is_integer() else float(v)
    if isinstance(v, str):
        try:
            f = float(v.replace(",", ""))
            return int(f) if f.is_integer() else f
        except ValueError:
            return None
    return None


def _activity_id(region, gameplay, start_iso):
    d = (C.parse_iso(start_iso) or datetime(2026, 1, 1)).strftime("%Y%m%d")
    return "%s_%s_%s" % (region.lower(), gameplay, d)


# ----------------------------------------------------------------------------- 补全声明的取值（生成与修改共用，保证与配置一致）
def assumption_value(cfg, path):
    tw, lim, tiers = cfg.get("time_window", {}), cfg.get("limits", {}), cfg.get("tiers", [])
    if path == "time_window":
        return "%s 至 %s（%s）" % (C.fmt_local(tw.get("start")), C.fmt_local(tw.get("end")), tw.get("timezone"))
    if path == "time_window.timezone":
        return str(tw.get("timezone"))
    if path in ("locales",):
        return " / ".join(cfg.get("locales") or [])
    if path == "default_locale":
        return str(cfg.get("default_locale"))
    if path.startswith("limits."):
        v = lim.get(path.split(".", 1)[1])
        return "null（不限）" if v is None else str(v)
    if path == "tiers[*].probability":
        return " / ".join("%g" % t["probability"] for t in tiers)
    if path == "tiers[*].stock_total":
        return " / ".join(str(t["stock_total"]) for t in tiers)
    if path == "tiers[*].reward":
        return " / ".join(C.reward_label(t["reward"], "zh") for t in tiers)
    m = re.match(r"^tiers\[(\d+)\](?:\.(.+))?$", path)
    if m:
        i = int(m.group(1))
        if i >= len(tiers):
            return ""
        t = tiers[i]
        sub = m.group(2)
        if sub is None:
            return "%s，概率 %g，库存 %d" % (C.reward_label(t["reward"], "zh"), t["probability"], t["stock_total"])
        if sub == "probability":
            return "%g" % t["probability"]
        if sub == "stock_total":
            return str(t["stock_total"])
        if sub == "reward":
            return C.reward_label(t["reward"], "zh")
    if path.startswith("gameplay_rules."):
        return str((cfg.get("gameplay_rules") or {}).get(path.split(".", 1)[1]))
    return ""


def sync_assumptions(cfg):
    for a in cfg.get("assumptions", []):
        v = assumption_value(cfg, a["path"])
        if v:
            a["value"] = v


# ----------------------------------------------------------------------------- 一句话生成
def generate(text):
    """返回 result：{status, config, issues, questions, validation, calls, notes}。"""
    rec = llm.Recorder()
    notes = []
    try:
        slots, _ = llm.chat_json(prompts.PARSE_SYSTEM, prompts.parse_user(text, _today()), rec, "parse")
    except (llm.LLMUnavailable, ValueError) as e:
        return {"status": "failed", "config": None, "issues": [], "questions": [],
                "validation": {"passed": False, "errors": [str(e)]}, "calls": rec.calls, "notes": notes}
    return _complete(text, slots, rec, notes)


def _complete(text, slots, rec, notes):
    issues = []
    questions = list(q for q in (slots.get("questions") or []) if isinstance(q, str))
    dropped = []
    for p in slots.get("problems") or []:
        if isinstance(p, dict) and p.get("type") in ("invalid", "ambiguous") and p.get("message"):
            it = {"path": str(p.get("path") or ""), "type": p["type"], "message": p["message"]}
            if it["type"] == "invalid":
                # "不合理"一律由程序复核（概率之和、次数与中奖上限、时间先后都在下面重新计算），模型的判断只作提示
                notes.append("模型认为不合理、但程序复核不成立的提示：%s" % it["message"])
                continue
            if _defaultable_missing(it) or _limits_noise(it):
                dropped.append(it)
            else:
                issues.append(it)
    if not issues and not dropped and (slots.get("problems") or []):
        questions = []
    if dropped:
        notes.append("模型提出的 %d 条“未说明”类问题属于可补全参数，改为补全并写入 assumptions：%s" % (
            len(dropped), "；".join(d["message"] for d in dropped)))
        questions = [q for q in questions if not any(k in q for k in ("几点", "时区", "库存", "中奖率", "概率", "语言"))] \
            if not issues else questions

    # ---- 站点：模型结果 ∪ 程序识别；多于一个 → 追问
    llm_sites = [r for r in (C.resolve_region(s) for s in slots.get("sites") or []) if r]
    det_sites = C.regions_mentioned(text)
    all_sites = list(dict.fromkeys(det_sites + [s for s in llm_sites if s not in det_sites]))
    if len(all_sites) > 1:
        names = "、".join("%s（%s）" % (C.sites()[r]["name_zh"], r) for r in all_sites)
        # 站点冲突由程序统一说明一次；模型对同一件事的问题和追问去掉，避免重复
        issues = [i for i in issues if re.split(r"[.\[]", i["path"])[0] not in ("region", "sites", "site")]
        questions = [x for x in questions if not re.search(r"站点|哪个站|哪一个站|\bsites?\b", x, re.I)]
        issues.insert(0, {"path": "region", "type": "ambiguous",
                          "message": "需求同时点名了 %s。一个活动只对应一个站点，不能合并成一份配置" % names})
        curs = sorted({C.sites()[r]["currency"] for r in all_sites})
        q = ["需求点了 %d 个站点，是否拆成 %d 个活动分别配置（%s）？" % (len(all_sites), len(all_sites), names)]
        if len(curs) > 1:
            q.append("各站点币种不同（%s），“奖品一模一样”是指面值数字相同，还是按汇率折算成等值金额？" % " / ".join(curs))
        questions = q + [x for x in questions if x not in q]
    if not all_sites:
        issues.append({"path": "region", "type": "ambiguous", "message": "需求没有说明是哪个站点"})
        questions.append("这场活动给哪个站点？")
    region = all_sites[0] if all_sites else None

    # ---- 概率之和等硬性不合理（程序再算一遍，不依赖模型）
    raw_tiers = [t for t in (slots.get("tiers") or []) if isinstance(t, dict)]
    given_p = [_num(t.get("probability")) for t in raw_tiers]
    given_p = [p / 100.0 if p is not None and p > 1 else p for p in given_p]
    if any(p is not None for p in given_p):
        tot = sum(p for p in given_p if p is not None)
        if tot > 1 + 1e-9:
            if not any(i["type"] == "invalid" and "probab" in i["path"] for i in issues):
                issues.insert(0, {"path": "tiers[*].probability", "type": "invalid",
                                  "message": "各档中奖率之和为 %.0f%%，超过 100%%，无法执行" % (tot * 100)})
            if not any("中奖率" in q for q in questions):
                questions.append("各档中奖率加起来不能超过 100%%（现在是 %.0f%%），请给出调整后的中奖率。" % (tot * 100))
    for i, t in enumerate(raw_tiers):
        sv, pv = _num(t.get("stock")), _num(t.get("probability"))
        if (sv is not None and sv < 0) or (pv is not None and pv < 0):
            issues.insert(0, {"path": "tiers[%d]" % i, "type": "invalid", "message": "第 %d 档的库存或中奖率是负数，无法执行" % (i + 1)})
            questions.append("第 %d 档的库存和中奖率应为多少？" % (i + 1))
    pud_raw, puw_raw = _num(slots.get("per_user_draws")), slots.get("per_user_wins")
    puw_num = _num(puw_raw) if puw_raw != "unlimited" else None
    if pud_raw is not None and pud_raw < 1:
        issues.append({"path": "limits.per_user_draws", "type": "invalid", "message": "每人参与次数必须至少 1 次"})
    if pud_raw is not None and puw_num is not None and puw_num > pud_raw:
        issues.append({"path": "limits.per_user_wins", "type": "invalid",
                       "message": "最多中奖 %s 次大于参与次数 %s 次" % (puw_num, pud_raw)})

    if any(i["type"] == "invalid" for i in issues):
        return _stop("blocked", issues, questions, rec, notes)
    if issues:
        return _stop("clarification_required", issues, questions, rec, notes)

    site = C.sites()[region]
    A = []   # assumptions

    def assume(path, reason):
        A.append({"path": path, "value": "", "reason": reason})

    # ---- 玩法
    det_g = detect_gameplay(text)
    gameplay = slots.get("gameplay") if slots.get("gameplay") in C.GAMEPLAYS else None
    if det_g and det_g[0] != gameplay:
        notes.append("玩法：模型给出 %s，按关键词规则取主要动作 %s" % (gameplay, det_g[0]))
        gameplay = det_g[0]
    if gameplay is None:
        gameplay = "mystery_box"
        assume("gameplay", "需求没有说明玩法，默认用本作品的抽吊牌（服务器揭晓结果，归入 mystery_box）")

    # ---- 语言
    det_l = detect_languages(text)
    llm_l = [str(x).split("-")[0].lower() for x in (slots.get("locales") or []) if isinstance(x, str)]
    locales = det_l or list(dict.fromkeys(llm_l))
    if det_l and llm_l and set(det_l) != set(llm_l):
        notes.append("语言：模型给出 %s，按原文语言词取 %s" % (llm_l, det_l))
    locales_assumed = False
    if not locales:
        locales = [site["main_locale"]]
        locales_assumed = True
        assume("locales", "需求没有说明语言，按站点主语言 %s 补全" % site["main_locale"])
    dl = slots.get("default_locale")
    dl = dl.split("-")[0].lower() if isinstance(dl, str) else None
    if dl not in locales:
        dl = None
    if dl is None:
        dl = site["main_locale"] if site["main_locale"] in locales else locales[0]
        if len(locales) > 1:
            assume("default_locale", "需求列了多种语言但没说默认哪种，按站点主语言补全")
        elif locales_assumed:
            assume("default_locale", "随语言补全一起确定")

    # ---- 时区
    tz = detect_timezone(text)
    llm_tz = slots.get("timezone") if C.zone(slots.get("timezone")) else None
    if tz is None and llm_tz and explicit_tz_mentioned(text):
        tz = llm_tz
    tz_assumed = tz is None
    if tz is None:
        tz = site["default_timezone"]

    # ---- 日期（原文正好两个日期时以原文为准，交叉核对模型）
    festival = detect_festival(text) or slots.get("festival")
    dd = detect_dates(text)
    sd, ed = slots.get("start_date"), slots.get("end_date")
    if len(dd) == 2:
        rsd, red = "2026-%02d-%02d" % dd[0], "2026-%02d-%02d" % dd[1]
        if (sd, ed) != (rsd, red):
            notes.append("日期：模型给出 %s ~ %s，按原文取 %s ~ %s" % (sd, ed, rsd, red))
        sd, ed = rsd, red
    st_t = slots.get("start_time") or "00:00"
    en_t = slots.get("end_time") or "23:59:59"
    dates_assumed = False
    try:
        date.fromisoformat(sd)
        date.fromisoformat(ed)
    except (TypeError, ValueError):
        dates_assumed = True
        md = FESTIVAL_DEFAULT.get(festival or "")
        if md:
            sd, ed = "2026-%s" % md[0], "2026-%s" % md[1]
        else:
            t0 = datetime.now().date() + timedelta(days=1)
            sd, ed = t0.isoformat(), (t0 + timedelta(days=6)).isoformat()
    if ed < sd:
        return _stop("blocked", [{"path": "time_window", "type": "invalid", "message": "结束日期早于开始日期"}],
                     ["活动的开始和结束日期分别是哪天？"], rec, notes)
    if len(en_t) == 5:
        en_t += ":59" if en_t.endswith(":59") else ":00"
    try:
        tw = {"start": C.local_iso(sd, st_t if len(st_t) > 5 else st_t + ":00", tz), "end": C.local_iso(ed, en_t, tz), "timezone": tz}
    except (TypeError, ValueError):
        notes.append("时间：模型给出的时刻无法解析（%s / %s），按 00:00 至 23:59:59" % (st_t, en_t))
        tw = {"start": C.local_iso(sd, "00:00:00", tz), "end": C.local_iso(ed, "23:59:59", tz), "timezone": tz}
    if dates_assumed:
        assume("time_window", "需求没有给出活动日期，按%s常见档期补全，时区取站点默认 %s" % (festival or "近期", tz))
    elif tz_assumed:
        extra = "；该站点横跨多个时区，按站点默认时区切日" if site["multi_timezone"] else ""
        assume("time_window.timezone", "需求没写城市或时区，按站点默认时区 %s%s" % (tz, extra))

    # ---- 次数
    pud = pud_raw if isinstance(pud_raw, int) and pud_raw >= 1 else None
    if pud is None:
        pud = 1
        assume("limits.per_user_draws", "需求没有说明每人次数，默认每人 1 次")
    rp = slots.get("reset_period") if slots.get("reset_period") in ("daily", "none") else None
    if rp is None:
        if re.search(r"每[天日]", text) and not re.search(r"每[天日](开|解锁)一格", text):
            rp = "daily"
            notes.append("重置周期：原文有“每天”，按 daily")
        elif re.search(r"整场|全程|全场", text):
            rp = "none"
            notes.append("重置周期：原文有“整场”，按 none")
        else:
            rp = "none"
            assume("limits.reset_period", "需求没有说“每天”，按整场活动累计")
    if puw_raw is None:
        m = re.search(r"最多(?:只能)?中\s*(\d+|[一两二三四五])\s*次", text)
        if re.search(r"不限中奖|中奖次数不限|不限制中奖", text):
            puw_raw = "unlimited"
        elif m:
            puw_num = _cn_int(m.group(1))
        if puw_raw is not None or m:
            notes.append("中奖上限：模型未给出，按原文补回")
    if puw_raw == "unlimited":
        puw = None
    elif isinstance(puw_num, int) and puw_num >= 0:
        puw = puw_num
    else:
        puw = 1
        assume("limits.per_user_wins", "需求没有说明中奖上限，默认整场最多中 1 次，控制奖品集中度")

    # ---- 奖品档位
    cur = site["currency"]
    tiers, order_mode = [], slots.get("tiers_order")
    for i, t in enumerate(raw_tiers):
        typ = t.get("type") if t.get("type") in C.REWARD_TYPES else None
        val = _num(t.get("value"))
        if typ is None:
            tiers.append(None)
            continue
        if typ in ("free_shipping", "gift"):
            val = 1
        rw = {"type": typ, "value": val}
        if typ in ("coupon", "product"):
            c = (t.get("currency") or "").upper() or None
            if c and c != cur:
                return _stop("clarification_required", [{"path": "tiers[%d].reward.currency" % i, "type": "ambiguous",
                             "message": "需求写的币种 %s 与 %s 的币种 %s 不一致" % (c, site["name_zh"], cur)}],
                             ["奖品用哪种币种发放：%s 还是站点币种 %s？" % (c, cur)], rec, notes)
            rw["currency"] = cur
        tiers.append({"reward": rw, "stock": _num(t.get("stock")), "probability": given_p[i] if i < len(given_p) else None})
    n_given = len(tiers)
    tier_count = _num(slots.get("tier_count"))
    want = max(n_given, tier_count or 0) or 3
    hi, lo = COUPON_LADDER.get(cur, (50, 15))
    ladder = [{"type": "coupon", "value": hi, "currency": cur}, {"type": "coupon", "value": lo, "currency": cur},
              {"type": "free_shipping", "value": 1}, {"type": "points", "value": 100}, {"type": "points", "value": 50}]
    missing_reward = [i for i, t in enumerate(tiers) if t is None]
    present = {(t["reward"]["type"], t["reward"]["value"]) for t in tiers if t}
    pool = [rw for rw in ladder if (rw["type"], rw["value"]) not in present]
    for i in range(want):
        if i < len(tiers) and tiers[i] is not None:
            continue
        rw = dict(pool.pop(0)) if pool else {"type": "points", "value": 20 * (want - i)}
        item = {"reward": rw, "stock": None, "probability": given_p[i] if i < len(given_p) else None}
        if i < len(tiers):
            tiers[i] = item
        else:
            tiers.append(item)
    if n_given == 0:
        assume("tiers[*].reward", "需求没有指定奖品内容，按面值递减补全 %d 档" % want)
    else:
        for i in missing_reward:
            assume("tiers[%d].reward" % i, "需求没有说明这一档的奖品内容，按面值递减补全")
        for i in range(n_given, want):
            assume("tiers[%d]" % i, "需求说分 %d 档但只点名了 %d 档，其余档位由系统补全" % (want, n_given))
        if order_mode == "listed" and n_given > 1:
            assume("tiers[*].reward", "奖品内容按需求原文；需求没写哪档最高，档位先后由系统决定：按列出的顺序排（同类型面值从高到低）")
        elif order_mode == "top_only" and n_given > 1:
            assume("tiers[*].reward", "需求只点名了最高一档，其余档位的顺序由系统决定")

    # 概率与库存：自洽地补全
    n = len(tiers)
    known_p = [t["probability"] for t in tiers]
    known_s = [t["stock"] if isinstance(t["stock"], int) and t["stock"] >= 0 else None for t in tiers]
    days = max(1, (date.fromisoformat(ed) - date.fromisoformat(sd)).days + 1)
    est_draws = EST_USERS * pud * (days if rp == "daily" else 1)
    if all(p is None for p in known_p):
        if all(s is not None for s in known_s) and sum(known_s) > 0:
            tot = float(sum(known_s))
            probs = [max(0.0001, _round_p(TARGET_WIN_RATE * s / tot)) for s in known_s]
            reason = "需求没有给中奖率，按各档库存占比分配，整体中奖率约 %d%%，各档预计在约 %d 次参与后同步发完" % (
                round(sum(probs) * 100), int(tot / max(sum(probs), 1e-9)))
        else:
            base = {1: [0.3], 2: [0.05, 0.35], 3: [0.01, 0.09, 0.3], 4: [0.01, 0.05, 0.2, 0.3],
                    5: [0.005, 0.02, 0.075, 0.15, 0.25]}.get(n) or [round(0.5 / n, 4)] * n
            probs = list(base)
            reason = "需求没有给中奖率，按头奖稀缺、低档常见的阶梯补全，合计 %.2f" % sum(probs)
        for t, p in zip(tiers, probs):
            t["probability"] = p
        assume("tiers[*].probability", reason)
    else:
        rest = [i for i, p in enumerate(known_p) if p is None]
        if rest:
            left = max(0.0, 1 - sum(p for p in known_p if p is not None))
            share = min(0.1, left / (2 * len(rest)))
            for i in rest:
                tiers[i]["probability"] = _round_p(share)
                assume("tiers[%d].probability" % i, "需求没有给这一档的中奖率，按剩余概率补全")
    stock_missing = [i for i, s in enumerate(known_s) if s is None]
    for i in stock_missing:
        tiers[i]["stock"] = max(1, int(math.ceil(tiers[i]["probability"] * est_draws)))
    if stock_missing:
        why = "按预计 %d 人参与、每人 %d 次%s估算：库存 ≈ 中奖率 × 预计参与次数" % (
            EST_USERS, pud, "、%d 天" % days if rp == "daily" else "")
        if len(stock_missing) == n:
            assume("tiers[*].stock_total", "需求没有给库存，" + why)
        else:
            for i in stock_missing:
                assume("tiers[%d].stock_total" % i, "需求没有给这一档的库存，" + why)

    # ---- 玩法规则
    rules = {}
    for k, v in (slots.get("gameplay_rules") or {}).items():
        if k in C.RULE_KEYS and _num(v) is not None and isinstance(_num(v), int):
            rules[k] = _num(v)
    det_rules = [("group_size", r"(\d+|[两二三四五六])\s*人(?:成团|拼团|团)"), ("leader_bonus_draws", r"团长(?:额外)?多(\d+|[一两二三])次"),
                 ("checkin_days_required", r"连续签到\s*(\d+|[一二三四五六七八九十])\s*[天晚日]"),
                 ("invite_required", r"邀请满?\s*(\d+|[一两二三四五六七八九十])\s*(?:个|位|名)?好友"),
                 ("share_bonus_draws", r"分享[^，。；]*?(?:额外|多)(?:再)?(?:抽|获得|得)?\s*(\d+|[一两二三])\s*次")]
    for k, rx in det_rules:
        m = re.search(rx, text)
        if m and k not in rules and _cn_int(m.group(1)) is not None:
            rules[k] = _cn_int(m.group(1))
            notes.append("玩法规则 %s：模型未给出，按原文补回 %s" % (k, rules[k]))
    need = {"group_buy": ("group_size", 3), "checkin": ("checkin_days_required", 7), "assist": ("invite_required", 3)}
    if gameplay in need and need[gameplay][0] not in rules:
        rules[need[gameplay][0]] = need[gameplay][1]
        assume("gameplay_rules.%s" % need[gameplay][0], "玩法需要这个参数但需求没给，按常见设置补全")
    custom = {k: v for k, v in (slots.get("custom_rules") or {}).items()
              if isinstance(k, str) and re.match(r"^[a-z][a-z0-9_]{1,40}$", k) and k not in C.RULE_KEYS}
    rules.update(custom)

    # ---- 组装
    cfg_tiers = []
    for i, t in enumerate(tiers):
        cfg_tiers.append({"prize_id": _prize_id(i, t["reward"]), "probability": t["probability"],
                          "stock_total": int(t["stock"]), "reward": t["reward"]})
    ids = [t["prize_id"] for t in cfg_tiers]
    for i, pid in enumerate(ids):
        if ids.count(pid) > 1:
            cfg_tiers[i]["prize_id"] = "%s_%d" % (pid, i + 1)
    cfg = {
        "schema_version": "o4-fittingroom-1",
        "activity_id": _activity_id(region, gameplay, tw["start"]),
        "source_prompt": text,
        "gameplay": gameplay,
        "region": region,
        "locales": locales,
        "default_locale": dl,
        "time_window": tw,
        "limits": {"per_user_draws": pud, "per_user_wins": puw, "reset_period": rp},
        "tiers": cfg_tiers,
        "gameplay_rules": rules,
        "festival": festival,
        "style_request": slots.get("style"),
        "assumptions": A,
    }
    sync_assumptions(cfg)
    copy_problems = apply_copy(cfg, rec, notes)
    cfg["ai"] = {"generated_by": "o4-fittingroom one-line config", "model": rec.calls[-1]["model"] if rec.calls else None,
                 "editable_fields": ["tiers", "limits", "copy", "theme", "time_window", "gameplay_rules"],
                 "notes": "多语言文案由模型生成，正式使用前建议请母语同事审校"}
    cfg["compliance"] = {"show_probabilities": True, "outcome_decided_by": "server"}
    v = C.validate(cfg)
    errors = [e["path"] + "：" + e["message"] for e in v["errors"]]
    return {"status": "generated", "config": cfg, "issues": [], "questions": [],
            "validation": {"passed": not errors, "errors": errors,
                           "warnings": [w["path"] + "：" + w["message"] for w in v["warnings"]] + copy_problems,
                           "cross_checks": notes},
            "calls": rec.calls, "notes": notes}


DEFAULTABLE = re.compile(r"^(time_window|limits|locales|default_locale|tiers\[(\*|\d+)\]\.(probability|stock_total)|gameplay_rules)")
MISSING_WORDS = re.compile(r"没有给|没给|未给|未说明|没有说明|没说|未指定|未提供|缺少|没有提供|not (given|specified)")
REAL_AMBIG = re.compile(r"去年|上次|上一次|周[一二三四五六日天]|星期|翻倍|矛盾|冲突|两个|多个|哪一个|哪个站")


def _defaultable_missing(issue):
    """模型常把"没说时间/库存"当成歧义；这些都有默认值，应补全而不是追问。"""
    return (issue["type"] == "ambiguous" and DEFAULTABLE.match(issue["path"] or "") is not None
            and MISSING_WORDS.search(issue["message"]) is not None and REAL_AMBIG.search(issue["message"]) is None)


def _limits_noise(issue):
    """次数、中奖上限、重置周期都有明确取值或默认值，模型对它们的"歧义"多为过度解读（如"1 次却不限中奖"）。"""
    return issue["path"].split(".")[-1] in ("per_user_wins", "per_user_draws", "reset_period") and REAL_AMBIG.search(issue["message"]) is None


def _stop(status, issues, questions, rec, notes):
    if status == "clarification_required" and not questions:
        questions = ["请补充：" + i["message"] for i in issues]
    return {"status": status, "config": None, "issues": issues, "questions": questions,
            "validation": {"passed": False, "errors": ["%s：%s" % (i["path"], i["message"]) for i in issues],
                           "cross_checks": notes},
            "calls": rec.calls, "notes": notes}


# ----------------------------------------------------------------------------- 文案：生成 + 防许诺检查
PROMISE_WORDS = ["guarantee", "garant", "everyone wins", "you won", "you've won", "sure win", "100%", "必中", "人人有奖",
                 "稳赢", "保证中奖", "包中", "一定中", "确定中奖", "ganaste", "ganhou", "当選確定", "必ず当たる", "مضمون"]
# 文案合规过滤：模型生成的文案里一旦出现常见真实服饰/电商品牌名，就拒用并重写。
# 赛题要求作品内容不出现真实品牌，所以这里只存品牌名（小写）的 SHA-256 前 16 位，源码里不写品牌原文。
BRAND_HASHES = frozenset(['0681c0b3731722d0', '08bb42a30ca57f34', '1a637788c9e469bd', '56089dd0e1dfd48e', '5849f0dbde1a6968', '5dd95c98aff2e783', 'a9aa319f40ddff4a', 'b0b28369e9cfa35b', 'cbc62794911ff31b', 'e34917c0ed55cb9b', 'fb1d2d7b10245525'])


def brand_hits(text):
    """文案里命中的品牌词（单词或相邻两词），只返回命中个数对应的打码形式，日志里也不出现品牌原文"""
    toks = re.findall(r"[a-z&]+", (text or "").lower())
    cands = toks + [a + " " + b for a, b in zip(toks, toks[1:])]
    return [c[0] + "*" * (len(c) - 1) for c in cands if hashlib.sha256(c.encode()).hexdigest()[:16] in BRAND_HASHES]
ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
STYLE_PALETTES = {
    "calm": ("#1F3A34", "#C9A227", "#F5F0E6", "#1B1B1B"),
    "bold": ("#C2185B", "#FFB300", "#FFF6EC", "#1A1A1A"),
    "bright": ("#0277BD", "#FF7043", "#FFFDF6", "#1A1A1A"),
    "warm": ("#8C3B1F", "#E0A93B", "#FBF3E8", "#2A1B14"),
}


def _digits(s):
    return re.findall(r"\d+", (s or "").translate(ARABIC_DIGITS).replace(",", "").replace(".", " "))


FEST_DIGIT_RE = re.compile(r"(?:双\s*)?1[12]\s*[.·/]?\s*1[12]|双\s*1[12]")


def _copy_digits(s):
    """文案中的数字（节点名里的 11.11 / 12.12 / 双 11 不算）。"""
    return _digits(FEST_DIGIT_RE.sub(" ", s or ""))


def copy_facts(cfg):
    tiers = [{"prize_id": t["prize_id"], "reward": C.reward_label(t["reward"], "en")} for t in cfg["tiers"]]
    return {
        "site": C.sites()[cfg["region"]]["name_zh"] if cfg["region"] in C.sites() else cfg["region"],
        "festival": FESTIVAL_EN.get(cfg.get("festival") or "", cfg.get("festival") or "Sale"),
        "gameplay_label": C.GAMEPLAYS.get(cfg["gameplay"], cfg["gameplay"]), "locales": cfg["locales"],
        "style_request": cfg.get("style_request"), "tiers": tiers, "rules_en": C.rule_summary(cfg, "en"),
        "rtl_locales": [l for l in cfg["locales"] if l in ("ar", "he", "fa", "ur")],
    }


def check_copy(cfg, out):
    """返回问题列表；为空表示通过。"""
    probs = []
    locs = cfg["locales"]
    copy_ = out.get("copy") or {}
    rules_digits = sorted(_digits(C.rule_summary(cfg, "en")))
    for l in locs:
        c = copy_.get(l) or {}
        for k in ("title", "subtitle", "cta", "share_text", "rules"):
            if not isinstance(c.get(k), str) or not c[k].strip():
                probs.append("copy.%s.%s 缺失" % (l, k))
        for k in ("title", "subtitle", "cta", "share_text"):
            if isinstance(c.get(k), str) and _copy_digits(c[k]):
                probs.append("copy.%s.%s 含数字（数字只能由页面按配置显示）" % (l, k))
        rd = sorted(_digits(c.get("rules")))
        if isinstance(c.get("rules"), str) and any(rd.count(d) < rules_digits.count(d) for d in set(rules_digits)):
            probs.append("copy.%s.rules 与规则原文的数字不一致" % l)
        np_ = (out.get("no_prize") or {}).get(l)
        if not isinstance(np_, str) or not np_.strip():
            probs.append("no_prize.%s 缺失" % l)
        elif _copy_digits(np_):
            probs.append("no_prize.%s 含数字" % l)
    for t in cfg["tiers"]:
        names = (out.get("tier_names") or {}).get(t["prize_id"]) or {}
        for l in locs:
            nm = names.get(l)
            if not isinstance(nm, str) or not nm.strip():
                probs.append("tier_names.%s.%s 缺失" % (t["prize_id"], l))
            elif t["reward"]["type"] in ("coupon", "points", "product") and \
                    ("%g" % t["reward"]["value"]).replace(".0", "") not in "".join(_digits(nm)) + " ".join(_digits(nm)):
                probs.append("tier_names.%s.%s 没有写对面值 %g" % (t["prize_id"], l, t["reward"]["value"]))
    blob = json.dumps(out, ensure_ascii=False).lower()
    for w in PROMISE_WORDS:
        if w.lower() in blob:
            probs.append("文案含许诺性用语“%s”" % w)
    for w in brand_hits(blob):
        probs.append("文案含真实品牌名“%s”" % w)
    return probs


FESTIVAL_AR = {"Black Friday": "الجمعة البيضاء", "Cyber Monday": "الاثنين الإلكتروني", "Year-End Sale": "تخفيضات نهاية العام",
               "Anniversary": "الذكرى السنوية", "Members' Day": "يوم الأعضاء", "Back to School": "العودة إلى المدارس",
               "Mid-Year Clearance": "تصفية منتصف العام", "New Year Countdown": "العد التنازلي للعام الجديد", "Big Sale": "التخفيضات الكبرى"}


def fallback_copy(cfg):
    """模型不可用或文案不合格时的模板。英语、阿语有现成模板；其余语言暂用英语模板（运营台会提示）。"""
    fest = FESTIVAL_EN.get(cfg.get("festival") or "", "Big Sale")
    en = {"title": "%s Lucky Look" % fest, "subtitle": "Draw a tag, pick a piece, build your look.",
          "cta": "Draw", "share_text": "I built my look. Which one suits me better, A or B?",
          "rules": C.rule_summary(cfg, "en")}
    ar = {"title": "Lucky Look · %s" % FESTIVAL_AR.get(fest, fest), "subtitle": "اسحب بطاقة، واختر قطعة، وكوِّن إطلالتك.",
          "cta": "اسحب", "share_text": "كوّنت إطلالتي. أيّهما يناسبني أكثر: A أم B؟", "rules": C.rule_summary(cfg, "ar")}
    nop = {"en": "No prize tag this time, but your look just gained a new piece.",
           "ar": "لا جائزة هذه المرة، لكن إطلالتك حصلت على قطعة جديدة."}
    lab = lambda l: "ar" if l == "ar" else "en"
    return {"copy": {l: dict(ar if l == "ar" else en) for l in cfg["locales"]},
            "no_prize": {l: nop[lab(l)] for l in cfg["locales"]},
            "tier_names": {t["prize_id"]: {l: C.reward_label(t["reward"], lab(l)) for l in cfg["locales"]} for t in cfg["tiers"]},
            "theme": {}}


def _theme(cfg, th):
    style = ((cfg.get("style_request") or "") + " " + str((th or {}).get("style") or "")).lower()
    key = "calm" if re.search(r"稳重|沉稳|calm|elegant|luxury", style) else "bold" if re.search(r"热烈|bold|vivid|festive", style) \
        else "warm" if re.search(r"暖|warm|gold", style) else "bright"
    p = STYLE_PALETTES[key]
    out = {"style": (th or {}).get("style") or key, "primary": p[0], "secondary": p[1], "background": p[2], "text": p[3]}
    for k in ("primary", "secondary", "background", "text"):
        v = (th or {}).get(k)
        if isinstance(v, str) and C.HEX_RE.match(v):
            out[k] = v.upper()
    if _contrast(out["text"], out["background"]) < 4.5:
        out["text"], out["background"] = p[3], p[2]
    out["rtl"] = any(l in ("ar", "he", "fa", "ur") for l in cfg["locales"]) and cfg["default_locale"] in ("ar", "he", "fa", "ur")
    out["motifs"] = [m for m in ((th or {}).get("motifs") or []) if isinstance(m, str)][:4]
    return out


def _contrast(a, b):
    def lum(h):
        rgb = [int(h[i:i + 2], 16) / 255.0 for i in (1, 3, 5)]
        rgb = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
    try:
        la, lb = lum(a), lum(b)
    except (ValueError, IndexError):
        return 0
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


# 奖品用法说明：中文给运营台看，其余按活动语言给顾客看（模板由程序给出，不经模型）；没有译文的语言页面回退英文
USAGE = {
    "coupon": {"zh": "已放入你的券包，活动期间结账时自动可用。", "en": "Added to your coupon wallet and applied at checkout during the event.",
               "ar": "أُضيفت إلى محفظة القسائم، وتُطبَّق تلقائيًا عند الدفع خلال فترة الحملة.",
               "ja": "クーポンウォレットに追加しました。キャンペーン期間中のお会計で自動的に適用されます。",
               "pt": "Adicionado à sua carteira de cupons e aplicado no checkout durante a campanha.",
               "es": "Añadido a tu monedero de cupones y aplicado al pagar durante la campaña.",
               "fr": "Ajouté à votre portefeuille de bons et appliqué au paiement pendant l'opération."},
    "product": {"zh": "活动价名额已为你保留，48 小时内在购物车结算即可。", "en": "Your featured-item price is held in your cart for 48 hours.",
                "ar": "سعر المنتج المختار محجوز لك في سلة التسوق لمدة 48 ساعة.",
                "ja": "対象商品の特別価格をカートで48時間お取り置きします。",
                "pt": "O preço do item em destaque fica reservado no seu carrinho por 48 horas.",
                "es": "El precio del artículo destacado se mantiene en tu carrito durante 48 horas.",
                "fr": "Le prix de l'article vedette est réservé dans votre panier pendant 48 heures."},
    "points": {"zh": "积分会在 24 小时内到账，可在结账时抵扣。", "en": "Points arrive in your account within 24 hours and can be used at checkout.",
               "ar": "تصل النقاط إلى حسابك خلال 24 ساعة، ويمكن استخدامها عند الدفع.",
               "ja": "ポイントは24時間以内に付与され、お会計時にご利用いただけます。",
               "pt": "Os pontos chegam à sua conta em até 24 horas e podem ser usados no checkout.",
               "es": "Los puntos llegan a tu cuenta en un plazo de 24 horas y puedes usarlos al pagar.",
               "fr": "Les points arrivent sur votre compte sous 24 heures et sont utilisables au paiement."},
    "free_shipping": {"zh": "免邮券已放入券包，下一单可用。", "en": "A free-shipping voucher is in your wallet for your next order.",
                      "ar": "قسيمة الشحن المجاني في محفظتك لطلبك القادم.",
                      "ja": "送料無料クーポンをウォレットに追加しました。次回のご注文でご利用いただけます。",
                      "pt": "Um cupom de frete grátis está na sua carteira para o próximo pedido.",
                      "es": "Tienes un cupón de envío gratis en tu monedero para tu próximo pedido.",
                      "fr": "Un bon de livraison gratuite vous attend dans votre portefeuille pour votre prochaine commande."},
    "gift": {"zh": "小礼品会随你的下一笔订单一起寄出。", "en": "Your gift ships with your next order.",
             "ar": "ستُشحن هديتك مع طلبك القادم.", "ja": "ギフトは次回のご注文と一緒にお届けします。",
             "pt": "Seu brinde será enviado com o seu próximo pedido.", "es": "Tu regalo se enviará con tu próximo pedido.",
             "fr": "Votre cadeau sera expédié avec votre prochaine commande."},
}
# 规则说明由程序按配置直接生成的语言（其余语言由模型翻译、程序核对数字）
PROGRAM_RULES = ("en", "ar")
TIER_COLORS = ["#C9A227", "#C2185B", "#0277BD", "#2E7D32", "#6A1B9A"]


def apply_copy(cfg, rec, notes, only_rules=False):
    """调用模型生成文案；防许诺检查不过则带着问题重试一次；仍不过则用模板兜底。返回提示列表。"""
    facts = json.dumps(copy_facts(cfg), ensure_ascii=False, indent=1)
    out, problems = None, []
    if llm.configured():
        user = prompts.copy_user(facts)
        for attempt in range(2):
            try:
                cand, _ = llm.chat_json(prompts.COPY_SYSTEM, user, rec, "copy" if attempt == 0 else "copy_retry",
                                        temperature=0.4 if attempt == 0 else 0.2)
            except (llm.LLMUnavailable, ValueError) as e:
                problems = ["文案生成失败：%s" % e]
                break
            problems = check_copy(cfg, cand)
            if not problems:
                out = cand
                break
            out = cand
            user = prompts.copy_user(facts) + "\nYour previous output had these problems, fix them all:\n- " + "\n- ".join(problems)
    fb = fallback_copy(cfg)
    if out is None:
        out = fb
        notes.append("文案：使用模板兜底")
    final_problems = check_copy(cfg, out)
    # 逐项兜底：哪一项不合格就换成模板，保证上线的文案一定合规
    copy_, nop, names = {}, {}, {}
    for l in cfg["locales"]:
        c = dict((out.get("copy") or {}).get(l) or {})
        for k in ("title", "subtitle", "cta", "share_text"):
            if not isinstance(c.get(k), str) or not c[k].strip() or _copy_digits(c[k]) or _bad(c[k]):
                c[k] = fb["copy"][l][k]
        rd = sorted(_digits(c.get("rules")))
        need = sorted(_digits(C.rule_summary(cfg, "en")))
        if l in PROGRAM_RULES:
            c["rules"] = C.rule_summary(cfg, l)
        elif not isinstance(c.get("rules"), str) or any(rd.count(d) < need.count(d) for d in set(need)) or _bad(c["rules"]):
            c["rules"] = C.rule_summary(cfg, "en")
        copy_[l] = {k: c[k] for k in ("title", "subtitle", "cta", "share_text", "rules")}
        v = (out.get("no_prize") or {}).get(l)
        nop[l] = v if isinstance(v, str) and v.strip() and not _copy_digits(v) and not _bad(v) else fb["no_prize"][l]
    for t in cfg["tiers"]:
        got = (out.get("tier_names") or {}).get(t["prize_id"]) or {}
        names[t["prize_id"]] = {}
        for l in cfg["locales"]:
            nm = got.get(l)
            ok = isinstance(nm, str) and nm.strip() and not _bad(nm)
            if ok and t["reward"]["type"] in ("coupon", "points", "product"):
                ok = ("%g" % t["reward"]["value"]) in " ".join(_digits(nm)).split() or ("%g" % t["reward"]["value"]) in "".join(_digits(nm))
            names[t["prize_id"]][l] = nm if ok else fb["tier_names"][t["prize_id"]][l]
    cfg["copy"] = copy_
    cfg["no_prize"] = {"i18n": {l: {"text": nop[l]} for l in cfg["locales"]}}
    for i, t in enumerate(cfg["tiers"]):
        t["i18n"] = {l: {"name": names[t["prize_id"]][l]} for l in cfg["locales"]}
        t["display"] = {"color": TIER_COLORS[i % len(TIER_COLORS)]}
        u = USAGE.get(t["reward"]["type"])
        t["usage"] = {l: u[l] for l in ["zh", "en"] + [x for x in cfg["locales"] if x not in ("zh", "en")] if l in u} if u else {}
    cfg["theme"] = _theme(cfg, out.get("theme"))
    final = {"copy": copy_, "no_prize": nop, "tier_names": names}
    left = check_copy(cfg, final)
    fixed = [p for p in final_problems if p not in left]
    return ["文案检查（已用模板替换）：" + p for p in fixed] + ["文案检查：" + p for p in left]


def _bad(s):
    low = (s or "").lower()
    return any(w.lower() in low for w in PROMISE_WORDS) or bool(brand_hits(low))


# ----------------------------------------------------------------------------- 一句话修改 / 复用
EDITABLE = re.compile(r"^(limits\.(per_user_draws|per_user_wins|reset_period)|tiers\[(\d+)\]\.(stock_total|probability|reward\.value)"
                      r"|gameplay_rules\.[a-z_]+)$")


def base_summary(cfg):
    return json.dumps({
        "activity_id": cfg.get("activity_id"), "region": cfg.get("region"), "gameplay": cfg.get("gameplay"),
        "festival": cfg.get("festival"), "locales": cfg.get("locales"), "time_window": cfg.get("time_window"),
        "limits": cfg.get("limits"), "gameplay_rules": cfg.get("gameplay_rules"),
        "tiers": [{"index": i, "prize_id": t["prize_id"], "reward": C.reward_label(t["reward"], "zh"),
                   "probability": t["probability"], "stock_total": t["stock_total"]} for i, t in enumerate(cfg.get("tiers", []))],
    }, ensure_ascii=False, indent=1)


def _set_path(cfg, path, value):
    m = re.match(r"^tiers\[(\d+)\]\.(.+)$", path)
    if m:
        t = cfg["tiers"][int(m.group(1))]
        keys = m.group(2).split(".")
        obj = t
        for k in keys[:-1]:
            obj = obj[k]
        obj[keys[-1]] = value
        return
    keys = path.split(".")
    obj = cfg
    for k in keys[:-1]:
        obj = obj.setdefault(k, {})
    obj[keys[-1]] = value


def _get_path(cfg, path):
    cur = cfg
    for key, idx in re.findall(r"([^.\[\]]+)|\[(\d+)\]", path):
        if key:
            if not isinstance(cur, dict) or key not in cur:
                return None
            cur = cur[key]
        else:
            if not isinstance(cur, list) or int(idx) >= len(cur):
                return None
            cur = cur[int(idx)]
    return cur


def modify(text, base_cfg):
    rec = llm.Recorder()
    notes = []
    try:
        ops, _ = llm.chat_json(prompts.MODIFY_SYSTEM, prompts.modify_user(base_summary(base_cfg), text, _today()), rec, "modify")
    except (llm.LLMUnavailable, ValueError) as e:
        return {"status": "failed", "config": None, "changes": [], "issues": [], "questions": [],
                "validation": {"passed": False, "errors": [str(e)]}, "calls": rec.calls, "notes": notes}
    return apply_modification(text, base_cfg, ops, rec, notes)


def apply_modification(text, base_cfg, ops, rec, notes):
    cfg = _copy.deepcopy(base_cfg)
    issues, questions = [], [q for q in (ops.get("questions") or []) if isinstance(q, str)]
    for p in ops.get("problems") or []:
        if isinstance(p, dict) and p.get("type") in ("invalid", "ambiguous") and p.get("message"):
            it = {"path": str(p.get("path") or ""), "type": p["type"], "message": p["message"]}
            if it["type"] == "invalid" or _defaultable_missing(it) or _limits_noise(it):
                notes.append("模型提示（程序复核不构成阻断）：%s" % it["message"])
                continue
            issues.append(it)
    if not issues:
        questions = []

    # ---- 目标站点：原文里除基准站点以外的站点（程序识别）与模型交叉核对
    base_region = base_cfg.get("region")
    mentioned = [r for r in C.regions_mentioned(text) if r != base_region]
    tgt = C.resolve_region(ops.get("target_site")) if ops.get("target_site") else None
    if len(mentioned) > 1:
        issues.append({"path": "region", "type": "ambiguous", "message": "一句话里点了多个目标站点：%s" % "、".join(mentioned)})
        questions.append("要复制到哪一个站点？一个活动只对应一个站点。")
    elif len(mentioned) == 1:
        if tgt and tgt != mentioned[0]:
            notes.append("目标站点：模型给出 %s，按原文取 %s" % (tgt, mentioned[0]))
        tgt = mentioned[0]
    if tgt == base_region:
        tgt = None
    is_reuse = ops.get("intent") == "reuse" or tgt is not None or bool(re.search(r"复制|复用|照搬", text))

    if any(i["type"] == "invalid" for i in issues):
        return _stop_mod("blocked", issues, questions, rec, notes)
    if issues:
        return _stop_mod("clarification_required", issues, questions, rec, notes)

    copy_dirty = False
    # 模型有时把"节点/站点/币种/语言/时区"也写进 set：映射到对应的专用字段，避免误拦截
    ALIAS = {"festival": "festival", "region": "target_site", "currency": "currency", "locales": "locales",
             "time_window.timezone": "timezone", "timezone": "timezone"}
    set_ops = []
    for item in (ops.get("set") or []):
        path = item.get("path") if isinstance(item, dict) else None
        if isinstance(path, str) and path in ALIAS:
            if not ops.get(ALIAS[path]):
                ops[ALIAS[path]] = item.get("value")
            notes.append("模型把 %s 写进了修改项，已按专用字段处理" % path)
        elif isinstance(path, str) and re.match(r"^tiers\[(\d+|\*)\]\.reward\.currency$", path):
            if not ops.get("currency"):
                ops["currency"] = item.get("value")
            notes.append("模型把币种写进了修改项，已按专用字段处理")
        elif isinstance(path, str) and path.startswith("time_window."):
            notes.append("时间以原文日期为准，忽略模型修改项 %s" % path)
        else:
            set_ops.append(item)
    # ---- 数值修改
    for item in set_ops:
        path, value = item.get("path"), item.get("value")
        if not isinstance(path, str) or not EDITABLE.match(path) or _get_path(cfg, path.rsplit(".", 1)[0] if path.startswith("tiers") else "limits") is None:
            issues.append({"path": str(path), "type": "ambiguous", "message": "无法修改字段 %s" % path})
            continue
        if path.endswith("per_user_wins") and (value is None or value == "unlimited"):
            value = None
        elif path.endswith("reset_period"):
            if value not in ("none", "daily"):
                issues.append({"path": path, "type": "invalid", "message": "重置周期只能是 none 或 daily"})
                continue
        else:
            value = _num(value)
            if value is None:
                issues.append({"path": path, "type": "invalid", "message": "%s 需要数值" % path})
                continue
            if path.endswith("probability") and value > 1:
                value = value / 100.0
        _set_path(cfg, path, value)
        if "reward.value" in path:
            copy_dirty = True
    for item in (ops.get("add") or []):
        path, delta = item.get("path"), _num(item.get("delta"))
        if not isinstance(path, str) or not EDITABLE.match(path) or delta is None or not isinstance(_get_path(cfg, path), (int, float)):
            issues.append({"path": str(path), "type": "ambiguous", "message": "无法在 %s 上追加 %s" % (path, item.get("delta"))})
            continue
        newv = _get_path(cfg, path) + delta
        _set_path(cfg, path, int(newv) if float(newv).is_integer() else newv)
        if "reward.value" in path:
            copy_dirty = True

    # ---- 复用：换站点、币种、时区、语言、时间
    new_assumptions = []
    if tgt:
        site = C.sites()[tgt]
        cfg["region"] = tgt
        cur = (ops.get("currency") or "").upper() or None
        if cur and cur != site["currency"]:
            issues.append({"path": "tiers[*].reward.currency", "type": "ambiguous",
                           "message": "要求的币种 %s 与 %s 的币种 %s 不一致" % (cur, site["name_zh"], site["currency"])})
        for t in cfg["tiers"]:
            if t["reward"]["type"] in ("coupon", "product"):
                t["reward"]["currency"] = site["currency"]
        copy_dirty = True
    elif ops.get("currency"):
        cur = ops["currency"].upper()
        if C.sites().get(base_region, {}).get("currency") != cur:
            issues.append({"path": "tiers[*].reward.currency", "type": "invalid",
                           "message": "站点 %s 的币种是 %s，不能单独改成 %s" % (base_region, C.sites().get(base_region, {}).get("currency"), cur)})
    site = C.sites().get(cfg["region"], {})
    det_l = detect_languages(text)
    loc = det_l or [str(x).split("-")[0].lower() for x in (ops.get("locales") or []) if isinstance(x, str)]
    if loc and loc != cfg["locales"]:
        cfg["locales"] = loc
        if cfg["default_locale"] not in loc:
            cfg["default_locale"] = site.get("main_locale") if site.get("main_locale") in loc else loc[0]
        copy_dirty = True
    elif tgt and site and not set(cfg["locales"]) <= set(site["locales"]):
        cfg["locales"] = [site["main_locale"]]
        cfg["default_locale"] = site["main_locale"]
        new_assumptions.append({"path": "locales", "value": "", "reason": "原活动语言不适用于新站点，按站点主语言补全"})
        copy_dirty = True
    elif tgt and site and site.get("main_locale") and site["main_locale"] not in cfg["locales"]:
        # 复用到别的站点、需求又没说语言：补上新站点的主语言并设为默认，原语言新站点也支持就保留
        keep = [l for l in cfg["locales"] if l in site["locales"]]
        cfg["locales"] = [site["main_locale"]] + keep
        cfg["default_locale"] = site["main_locale"]
        new_assumptions.append({"path": "locales", "value": "", "reason": "复用到 %s，需求没写语言，补上站点主语言 %s 并设为默认%s" % (
            site.get("name_zh"), site["main_locale"], ("，原语言 %s 该站点也支持，保留" % "/".join(keep)) if keep else "")})
        copy_dirty = True
    tz_txt = detect_timezone(text) or (ops.get("timezone") if C.zone(ops.get("timezone")) and explicit_tz_mentioned(text) else None)
    old_tz = cfg["time_window"]["timezone"]
    tz = tz_txt or (site.get("default_timezone") if tgt else old_tz)
    dd = detect_dates(text)
    sd, ed = ops.get("start_date"), ops.get("end_date")
    if len(dd) == 2:
        sd, ed = "2026-%02d-%02d" % dd[0], "2026-%02d-%02d" % dd[1]
    tw = cfg["time_window"]
    if sd and ed:
        st0, en0 = C.parse_iso(tw["start"]), C.parse_iso(tw["end"])
        tw["start"] = C.local_iso(sd, st0.time().replace(microsecond=0).isoformat() if st0 else "00:00:00", tz)
        tw["end"] = C.local_iso(ed, en0.time().replace(microsecond=0).isoformat() if en0 else "23:59:59", tz)
        tw["timezone"] = tz
    elif tz != old_tz:
        tw["start"], tw["end"], tw["timezone"] = C.relocalize(tw["start"], tz), C.relocalize(tw["end"], tz), tz
    if tgt and not tz_txt:
        has = [a for a in cfg.get("assumptions", []) if a["path"] in ("time_window", "time_window.timezone")]
        if has:
            for a in has:
                if a["path"] == "time_window.timezone" or not (sd and ed):
                    a["reason"] = "复用到 %s，时区按站点默认 %s" % (site.get("name_zh"), tz) + (
                        "；活动日期沿用原活动的当地日期" if a["path"] == "time_window" else "")
        else:
            new_assumptions.append({"path": "time_window.timezone", "value": "", "reason": "复用到 %s，需求没写时区，按站点默认 %s" % (site.get("name_zh"), tz)})
    if tz_txt or (sd and ed):
        # 新的时间与时区由运营明说，原有的时间类补全声明不再适用
        cfg["assumptions"] = [a for a in cfg.get("assumptions", []) if not (
            (a["path"] == "time_window.timezone" and tz_txt) or (a["path"] == "time_window" and sd and ed and tz_txt))]
        for a in cfg["assumptions"]:
            if a["path"] == "time_window" and sd and ed:
                a["path"] = "time_window.timezone"
                a["reason"] = "需求给了日期但没写时区，沿用原活动时区 %s" % tz
    if ops.get("festival") or (tgt and detect_festival(text)):
        f = detect_festival(text) or ops.get("festival")
        if f != cfg.get("festival"):
            cfg["festival"] = f
            copy_dirty = True
    if ops.get("copy_request"):
        copy_dirty = True
        cfg["style_request"] = (cfg.get("style_request") or "") + "；" + str((ops["copy_request"] or {}).get("tone") or "")

    if any(i["type"] == "invalid" for i in issues):
        return _stop_mod("blocked", issues, questions, rec, notes)
    if issues:
        return _stop_mod("clarification_required", issues, questions, rec, notes)

    if is_reuse:
        cfg["activity_id"] = _activity_id(cfg["region"], cfg["gameplay"], tw["start"])
        if cfg["activity_id"] == base_cfg.get("activity_id"):
            cfg["activity_id"] += "_copy"
        cfg["based_on"] = base_cfg.get("activity_id")
    cfg["source_prompt"] = text
    cfg["assumptions"] = cfg.get("assumptions", []) + new_assumptions
    sync_assumptions(cfg)

    # ---- 联动：规则摘要随配置更新；币种/面值/节点/语言/语气变化时重写文案
    if copy_dirty:
        keep_theme = cfg.get("theme")
        extra = apply_copy(cfg, rec, notes)
        if not ops.get("copy_request"):
            keep_unaffected_copy(cfg, base_cfg, notes)
        if keep_theme and not ops.get("copy_request"):
            cfg["theme"] = keep_theme
    else:
        extra = refresh_rules(cfg, base_cfg, rec, notes)
    if cfg.get("ai"):
        cfg["ai"]["model"] = rec.calls[-1]["model"] if rec.calls else cfg["ai"].get("model")
    v = C.validate(cfg)
    errors = [e["path"] + "：" + e["message"] for e in v["errors"]]
    return {"status": "reused" if is_reuse else "modified", "config": cfg, "changes": diff(base_cfg, cfg),
            "issues": [], "questions": [],
            "validation": {"passed": not errors, "errors": errors,
                           "warnings": [w["path"] + "：" + w["message"] for w in v["warnings"]] + extra, "cross_checks": notes},
            "calls": rec.calls, "notes": notes}


SITE_WORDS = {"AE": ["uae", "emirates"], "AU": ["australia", "aussie"], "BR": ["brazil", "brasil"], "CA": ["canada"],
              "DE": ["germany", "deutschland"], "ES": ["spain", "españa"], "FR": ["france"], "GB": ["britain", "united kingdom"],
              "ID": ["indonesia"], "IE": ["ireland", "irish"], "IN": ["india"], "IT": ["italy", "italia"], "JP": ["japan"],
              "KR": ["korea"], "MENA": ["middle east", "mena"], "MX": ["mexico", "méxico"], "NL": ["netherlands", "dutch"],
              "PL": ["poland", "polska"], "SA": ["saudi"], "SE": ["sweden"], "SG": ["singapore"], "TH": ["thailand"],
              "US": ["usa", "america"]}
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]


def keep_unaffected_copy(cfg, base, notes):
    """最小改动：文案因修改 / 复用重写后，原文案里不受这次修改影响的字段原样保留。
    "受影响"指原文提到了这次被换掉的币种、站点、节点或月份；奖品名只在奖品本身没变时保留。"""
    bc, cc = base.get("copy") or {}, cfg.get("copy") or {}
    stale = []
    cur = lambda c: {t["reward"].get("currency") for t in c.get("tiers") or [] if t["reward"].get("currency")}
    stale += [x.lower() for x in cur(base) - cur(cfg)]
    if base.get("region") != cfg.get("region"):
        stale += SITE_WORDS.get(base.get("region"), []) + [(C.sites().get(base.get("region")) or {}).get("name_zh", "")]
    if base.get("festival") != cfg.get("festival") and base.get("festival"):
        fe = FESTIVAL_EN.get(base["festival"], "")
        stale += [base["festival"], fe.lower()] + [w for w in re.findall(r"[a-z][a-z\-']{3,}", fe.lower()) if w not in ("sale", "day's")]
    bm = {C.parse_iso((base.get("time_window") or {}).get(k)).month for k in ("start", "end") if C.parse_iso((base.get("time_window") or {}).get(k))}
    nm = {C.parse_iso((cfg.get("time_window") or {}).get(k)).month for k in ("start", "end") if C.parse_iso((cfg.get("time_window") or {}).get(k))}
    stale += [MONTHS[m - 1] for m in bm - nm]
    stale = [w for w in stale if w]

    def fresh(v):
        if not isinstance(v, str) or not v.strip() or _copy_digits(v) or _bad(v):
            return False
        low = v.lower()
        return not any(re.search(r"(?<![a-z])%s(?![a-z])" % re.escape(w), low) for w in stale)
    kept = []
    for l in cfg["locales"]:
        if l not in bc or l not in cc:
            continue
        for k in ("title", "subtitle", "cta", "share_text"):
            if fresh(bc[l].get(k)) and cc[l].get(k) != bc[l][k]:
                cc[l][k] = bc[l][k]; kept.append("copy.%s.%s" % (l, k))
        bn = (((base.get("no_prize") or {}).get("i18n") or {}).get(l) or {}).get("text")
        if fresh(bn) and cfg["no_prize"]["i18n"].get(l, {}).get("text") != bn:
            cfg["no_prize"]["i18n"][l] = {"text": bn}; kept.append("no_prize.%s" % l)
    old = {t["prize_id"]: t for t in base.get("tiers") or []}
    for t in cfg["tiers"]:
        o = old.get(t["prize_id"])
        if o and o.get("reward") == t.get("reward"):
            for l in cfg["locales"]:
                on = ((o.get("i18n") or {}).get(l) or {}).get("name")
                if isinstance(on, str) and on.strip() and not _bad(on) and t["i18n"].get(l, {}).get("name") != on:
                    t["i18n"][l] = {"name": on}; kept.append("tiers[%s].i18n.%s" % (t["prize_id"], l))
    if kept:
        notes.append("最小改动：原文案中不受这次修改影响的 %d 项原样保留（%s）" % (len(kept), "、".join(kept)))
    return kept


def refresh_rules(cfg, base_cfg, rec, notes):
    """数值变了但文案不用重写时：只把各语言的规则说明同步成新数字。"""
    new_en, old_en = C.rule_summary(cfg, "en"), C.rule_summary(base_cfg, "en")
    if new_en == old_en or not isinstance(cfg.get("copy"), dict):
        return []
    others = [l for l in cfg["locales"] if l not in PROGRAM_RULES]
    for l in cfg["locales"]:
        if l in PROGRAM_RULES and l in cfg["copy"]:
            cfg["copy"][l]["rules"] = C.rule_summary(cfg, l)
    if not others:
        return []
    probs = []
    if llm.configured():
        sys_ = ("Translate the English promo rules into each requested language faithfully. Keep every number exactly. "
                "Output ONE JSON object: {\"rules\": {\"<locale>\": \"...\"}}")
        try:
            out, _ = llm.chat_json(sys_, json.dumps({"locales": others, "rules_en": new_en}, ensure_ascii=False), rec, "rules_translate")
        except (llm.LLMUnavailable, ValueError) as e:
            out, probs = {}, ["规则翻译失败：%s" % e]
    else:
        out = {}
    need = sorted(_digits(new_en))
    for l in others:
        tr = ((out or {}).get("rules") or {}).get(l)
        ok = isinstance(tr, str) and tr.strip() and not any(sorted(_digits(tr)).count(d) < need.count(d) for d in set(need)) and not _bad(tr)
        cfg["copy"].setdefault(l, {})["rules"] = tr if ok else new_en
        if not ok:
            probs.append("copy.%s.rules 翻译未通过数字核对，暂用英文规则" % l)
    return probs


def _stop_mod(status, issues, questions, rec, notes):
    r = _stop(status, issues, questions, rec, notes)
    r["changes"] = []
    return r


# ----------------------------------------------------------------------------- 差异
def diff(a, b, path=""):
    """叶子级差异，路径写具体下标（changes 要求）。"""
    out = []
    if isinstance(a, dict) and isinstance(b, dict):
        for k in list(a.keys()) + [k for k in b.keys() if k not in a]:
            if k in ("source_prompt",):
                continue
            p = "%s.%s" % (path, k) if path else k
            if k not in a:
                out.append({"path": p, "before": None, "after": b[k]})
            elif k not in b:
                out.append({"path": p, "before": a[k], "after": None})
            else:
                out += diff(a[k], b[k], p)
    elif isinstance(a, list) and isinstance(b, list) and not (path.endswith("locales")) and \
            all(isinstance(x, dict) for x in a + b):
        for i in range(max(len(a), len(b))):
            p = "%s[%d]" % (path, i)
            if i >= len(a):
                out.append({"path": p, "before": None, "after": b[i]})
            elif i >= len(b):
                out.append({"path": p, "before": a[i], "after": None})
            else:
                out += diff(a[i], b[i], p)
    elif a != b:
        out.append({"path": path, "before": a, "after": b})
    return out


SCORED_PREFIX = ("gameplay", "region", "locales", "default_locale", "time_window", "limits", "tiers", "gameplay_rules")


def is_scored_path(p):
    if re.match(r"^tiers\[\d+\]\.(i18n|display|usage)", p):
        return False
    return p.split(".")[0].split("[")[0] in SCORED_PREFIX
