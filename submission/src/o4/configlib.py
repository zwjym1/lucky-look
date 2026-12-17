# -*- coding: utf-8 -*-
"""活动配置：站点表、时区换算、运行时解析、完整校验、最小字段导出、人话规则摘要。

只依赖 Python 3.9+ 标准库。所有"确定性"的事情都在这里做，AI 只负责理解一句话。
"""
import csv
import math
import os
import re
from datetime import datetime, date, time as dtime, timedelta

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(os.path.dirname(HERE), "data")

GAMEPLAYS = {
    "wheel": "转盘", "scratch": "刮刮卡", "checkin": "签到", "group_buy": "拼团",
    "quiz": "测试导购", "mystery_box": "盲盒", "calendar": "倒数日历", "assist": "好友助力",
}
REWARD_TYPES = ("coupon", "free_shipping", "points", "gift", "product")
RULE_KEYS = {"group_size": 2, "leader_bonus_draws": 0, "share_bonus_draws": 0,
             "checkin_days_required": 1, "invite_required": 1}
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
DEFAULT_YEAR = 2026


# ----------------------------------------------------------------------------- 站点
_SITES = None


def sites():
    """sites.csv → {region: row}，row 中 locales 已拆成列表。"""
    global _SITES
    if _SITES is None:
        out = {}
        with open(os.path.join(DATA_DIR, "sites.csv"), encoding="utf-8") as f:
            for row in csv.DictReader(f):
                row = dict(row)
                row["locales"] = [x for x in row["locales"].split("|") if x]
                row["aliases"] = [x for x in (row.get("aliases") or "").split("|") if x]
                row["multi_timezone"] = row["multi_timezone"].strip().lower() == "true"
                out[row["region"]] = row
        _SITES = out
    return _SITES


def resolve_region(code):
    """站点代码或别名 → 标准代码；未知返回 None。"""
    if not isinstance(code, str):
        return None
    c = code.strip().upper()
    s = sites()
    if c in s:
        return c
    for r, row in s.items():
        if c in [a.upper() for a in row["aliases"]]:
            return r
    return None


# 中文名称 → 站点代码（用于确定性地发现"一句话里点了几个站点"）
_EXTRA_NAMES = {
    "MENA": ["中东与北非", "中东北非", "中东站", "中东"], "SA": ["沙特阿拉伯", "沙特"], "AE": ["阿联酋"],
    "US": ["美国"], "GB": ["英国"], "AU": ["澳大利亚", "澳洲"], "BR": ["巴西"], "CA": ["加拿大"],
    "DE": ["德国"], "ES": ["西班牙"], "FR": ["法国"], "ID": ["印度尼西亚", "印尼"], "IE": ["爱尔兰"],
    "IN": ["印度站", "印度"], "IT": ["意大利"], "JP": ["日本"], "KR": ["韩国"], "MX": ["墨西哥"],
    "NL": ["荷兰"], "PL": ["波兰"], "SE": ["瑞典"], "SG": ["新加坡"], "TH": ["泰国"],
}


def regions_mentioned(text):
    """返回一句话中出现的站点代码（按出现位置排序，去重）。"中东"被"中东与北非"覆盖时只算一次。"""
    hits = []
    taken = []
    names = sorted(((n, r) for r, ns in _EXTRA_NAMES.items() for n in ns), key=lambda x: -len(x[0]))
    for name, region in names:
        for m in re.finditer(re.escape(name), text):
            span = (m.start(), m.end())
            if any(a < span[1] and span[0] < b for a, b in taken):
                continue
            # "印度"不能误伤"印度尼西亚"；"西班牙语""意大利语"等是语言不是站点
            if name == "印度" and text[m.end():m.end() + 3].startswith("尼西亚"):
                continue
            if text[m.end():m.end() + 1] in ("语", "文"):
                continue
            taken.append(span)
            hits.append((m.start(), region))
    seen, out = set(), []
    for _, r in sorted(hits):
        if r not in seen:
            seen.add(r)
            out.append(r)
    return out


# ----------------------------------------------------------------------------- 时间
def zone(name):
    if not name or ZoneInfo is None:
        return None
    try:
        return ZoneInfo(name)
    except Exception:
        return None


def parse_iso(s):
    if not isinstance(s, str):
        return None
    try:
        dt = datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith("Z") else s)
    except ValueError:
        return None
    return dt if dt.utcoffset() is not None else None


def local_iso(d, t, tzname):
    """当地日期 + 当地时刻 + IANA 时区 → 带正确偏移的 RFC 3339 字符串。"""
    z = zone(tzname)
    if isinstance(d, str):
        d = date.fromisoformat(d)
    if isinstance(t, str):
        t = dtime.fromisoformat(t)
    dt = datetime.combine(d, t).replace(tzinfo=z)
    return dt.isoformat()


def relocalize(iso_str, tzname):
    """保持当地的墙上时间不变，换一个时区重算偏移（复用到另一站点时用）。"""
    dt = parse_iso(iso_str)
    if dt is None:
        return iso_str
    return local_iso(dt.date(), dt.time().replace(microsecond=0), tzname)


def fmt_local(iso_str):
    dt = parse_iso(iso_str)
    return dt.strftime("%Y-%m-%d %H:%M") if dt else str(iso_str)


# ----------------------------------------------------------------------------- 运行时解析（服务用）
def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def parse_runtime(cfg):
    """完整格式或最小格式 → 发奖服务使用的字段；不合法时抛出 ValueError（/api/reset 返回 400）。"""
    if not isinstance(cfg, dict):
        raise ValueError("配置必须是 JSON 对象")
    lim = cfg.get("limits") if isinstance(cfg.get("limits"), dict) else {}
    pud = cfg.get("per_user_draws", lim.get("per_user_draws"))
    puw = cfg.get("per_user_wins", lim.get("per_user_wins"))
    if not _is_int(pud) or pud < 1:
        raise ValueError("per_user_draws 必须是 >= 1 的整数")
    if puw is not None and (not _is_int(puw) or puw < 0):
        raise ValueError("per_user_wins 必须是 >= 0 的整数或 null")
    raw = cfg.get("tiers")
    if not isinstance(raw, list) or not raw:
        raise ValueError("tiers 必须是非空数组")
    tiers, total = [], 0.0
    for i, t in enumerate(raw):
        if not isinstance(t, dict):
            raise ValueError("tiers[%d] 必须是对象" % i)
        pid, p, s = t.get("prize_id"), t.get("probability"), t.get("stock_total")
        if not isinstance(pid, str) or not pid.strip():
            raise ValueError("tiers[%d].prize_id 必须是非空字符串" % i)
        if not _is_num(p) or not 0 <= p <= 1:
            raise ValueError("tiers[%d].probability 必须是 0 到 1 之间的数" % i)
        if not _is_int(s) or s < 0:
            raise ValueError("tiers[%d].stock_total 必须是 >= 0 的整数" % i)
        total += p
        tiers.append({"prize_id": pid, "probability": float(p), "stock_total": s})
    if len({t["prize_id"] for t in tiers}) != len(tiers):
        raise ValueError("prize_id 必须唯一")
    if total > 1 + 1e-9:
        raise ValueError("各档 probability 之和为 %.4f，不能超过 1" % total)
    tw = cfg.get("time_window") if isinstance(cfg.get("time_window"), dict) else {}
    start, end = parse_iso(tw.get("start")), parse_iso(tw.get("end"))
    if start is None or end is None:
        raise ValueError("time_window.start / end 必须是带时区偏移的 ISO 8601 时间")
    if start >= end:
        raise ValueError("time_window.start 必须早于 end")
    rp = lim.get("reset_period", cfg.get("reset_period", "none"))
    if rp not in ("none", "daily"):
        raise ValueError("reset_period 只能是 none 或 daily")
    aid = cfg.get("activity_id")
    if not isinstance(aid, str) or not aid.strip() or len(aid) > 200:
        raise ValueError("activity_id 必须是 1–200 个字符的字符串")
    rules = cfg.get("gameplay_rules") if isinstance(cfg.get("gameplay_rules"), dict) else {}
    return {"activity_id": aid, "per_user_draws": pud, "per_user_wins": puw, "tiers": tiers,
            "start": start, "end": end, "reset_period": rp,
            "timezone": tw.get("timezone") if zone(tw.get("timezone")) else None,
            "share_bonus_draws": rules.get("share_bonus_draws", 0) if _is_int(rules.get("share_bonus_draws")) else 0}


def to_min(cfg):
    """完整配置 → checker / /api/reset 使用的最小字段。"""
    lim = cfg.get("limits") or {}
    return {
        "activity_id": cfg["activity_id"],
        "per_user_draws": cfg.get("per_user_draws", lim.get("per_user_draws")),
        "per_user_wins": cfg.get("per_user_wins", lim.get("per_user_wins")),
        "time_window": {"start": cfg["time_window"]["start"], "end": cfg["time_window"]["end"]},
        "tiers": [{"prize_id": t["prize_id"], "probability": t["probability"], "stock_total": t["stock_total"]}
                  for t in cfg["tiers"]],
    }


# ----------------------------------------------------------------------------- 完整校验（运营确认前的程序把关）
def validate(cfg):
    """返回 {"errors": [...], "warnings": [...]}，每项 {"path", "message"}。有 error 时不允许生效。"""
    E, W = [], []

    def err(p, m):
        E.append({"path": p, "message": m})

    def warn(p, m):
        W.append({"path": p, "message": m})

    if not isinstance(cfg, dict):
        return {"errors": [{"path": "", "message": "配置必须是 JSON 对象"}], "warnings": []}
    try:
        parse_runtime(cfg)
    except ValueError as e:
        err("tiers" if "probab" in str(e) or "tiers" in str(e) or "prize" in str(e) else "", str(e))

    for k in ("activity_id", "gameplay", "region", "default_locale"):
        if not isinstance(cfg.get(k), str) or not cfg.get(k).strip():
            err(k, "%s 必须是非空字符串" % k)
    region = resolve_region(cfg.get("region"))
    if cfg.get("region") and region is None:
        warn("region", "站点 %s 不在 sites.csv 中，币种不做核对" % cfg.get("region"))
    if cfg.get("gameplay") and cfg["gameplay"] not in GAMEPLAYS:
        warn("gameplay", "玩法 %s 不是 8 个标准值之一（自定义玩法）" % cfg["gameplay"])

    locales = cfg.get("locales")
    if not isinstance(locales, list) or not locales or not all(isinstance(x, str) and x for x in locales):
        err("locales", "locales 必须是非空的字符串数组")
        locales = []
    if cfg.get("default_locale") and locales and cfg["default_locale"] not in locales:
        err("default_locale", "default_locale %s 不在 locales 中" % cfg["default_locale"])
    used = set((cfg.get("copy") or {}).keys())
    for t in cfg.get("tiers") or []:
        if isinstance(t, dict) and isinstance(t.get("i18n"), dict):
            used |= set(t["i18n"])
    np_ = ((cfg.get("no_prize") or {}).get("i18n") or {})
    used |= set(np_)
    extra = sorted(used - set(locales))
    if locales and extra:
        err("copy", "文案中出现了 locales 以外的语言：%s" % "、".join(extra))

    lim = cfg.get("limits")
    if not isinstance(lim, dict):
        err("limits", "缺少 limits 对象")
        lim = {}
    else:
        if "per_user_wins" not in lim:
            err("limits.per_user_wins", "per_user_wins 必须写出，不限时写 null")
        if lim.get("reset_period") not in ("none", "daily"):
            err("limits.reset_period", "reset_period 只能是 none 或 daily")
        pud, puw = lim.get("per_user_draws"), lim.get("per_user_wins")
        if _is_int(pud) and _is_int(puw) and puw > pud:
            err("limits.per_user_wins", "中奖上限 %d 大于参与次数上限 %d" % (puw, pud))

    tw = cfg.get("time_window") if isinstance(cfg.get("time_window"), dict) else None
    if tw is None:
        err("time_window", "缺少 time_window")
    else:
        z = zone(tw.get("timezone"))
        if z is None:
            err("time_window.timezone", "timezone 必须是有效的 IANA 时区名")
        for k in ("start", "end"):
            dt = parse_iso(tw.get(k))
            if dt is None:
                err("time_window.%s" % k, "必须是带时区偏移的 RFC 3339 时间")
            elif z is not None and dt.utcoffset() != dt.astimezone(z).utcoffset():
                err("time_window.%s" % k, "偏移量与 %s 当时的实际偏移不一致" % tw.get("timezone"))

    site_cur = sites().get(region, {}).get("currency") if region else None
    tiers = cfg.get("tiers") if isinstance(cfg.get("tiers"), list) else []
    for i, t in enumerate(tiers):
        rw = t.get("reward") if isinstance(t, dict) else None
        if not isinstance(rw, dict) or rw.get("type") not in REWARD_TYPES or not _is_num(rw.get("value")):
            err("tiers[%d].reward" % i, "reward 必须带 type（%s 之一）和数值 value" % " / ".join(REWARD_TYPES))
            continue
        if rw["type"] in ("coupon", "product"):
            cur = rw.get("currency")
            if not (isinstance(cur, str) and CURRENCY_RE.match(cur)):
                err("tiers[%d].reward.currency" % i, "优惠券和指定商品必须带 3 位大写币种")
            elif site_cur and cur != site_cur:
                err("tiers[%d].reward.currency" % i, "币种 %s 与站点 %s 的币种 %s 不一致" % (cur, region, site_cur))
            if rw["value"] <= 0:
                err("tiers[%d].reward.value" % i, "面值必须大于 0")
        elif "currency" in rw:
            warn("tiers[%d].reward.currency" % i, "%s 类奖品不需要 currency" % rw["type"])

    rules = cfg.get("gameplay_rules")
    if rules is not None and not isinstance(rules, dict):
        err("gameplay_rules", "gameplay_rules 必须是对象")
    elif isinstance(rules, dict):
        for k, low in RULE_KEYS.items():
            if k in rules and (not _is_int(rules[k]) or rules[k] < low):
                err("gameplay_rules.%s" % k, "必须是 >= %d 的整数" % low)

    if not isinstance(cfg.get("assumptions"), list):
        err("assumptions", "assumptions 必须是数组（没有补全时写 []）")

    # 合理性提示（不阻断）：库存相对于期望中奖数明显过多或过少
    if tiers and _is_int(lim.get("per_user_draws")):
        p_sum = sum(t.get("probability", 0) for t in tiers if isinstance(t, dict) and _is_num(t.get("probability")))
        if p_sum == 0:
            warn("tiers[*].probability", "所有档位概率都是 0，用户永远不会中奖")
        for i, t in enumerate(tiers):
            if isinstance(t, dict) and _is_num(t.get("probability")) and t.get("probability") > 0.5:
                warn("tiers[%d].probability" % i, "单档中奖率超过 50%%，请确认预算")
    theme = cfg.get("theme")
    if isinstance(theme, dict):
        for k in ("primary", "secondary", "background", "text"):
            if k in theme and not (isinstance(theme[k], str) and HEX_RE.match(theme[k])):
                warn("theme.%s" % k, "颜色应写成 #RRGGBB")
    return {"errors": E, "warnings": W}


# ----------------------------------------------------------------------------- 奖品名称与规则摘要（确定性生成，保证与配置一致）
def reward_label(rw, lang="zh"):
    t, v, c = rw.get("type"), rw.get("value"), rw.get("currency")
    vs = ("%g" % v) if _is_num(v) else str(v)
    if lang == "zh":
        return {"coupon": "%s %s 优惠券" % (vs, c), "product": "到手价 %s %s 指定商品" % (vs, c),
                "points": "%s 积分" % vs, "free_shipping": "免邮券", "gift": "惊喜小礼品"}.get(t, t)
    if lang == "ar":
        return {"coupon": "قسيمة خصم %s %s" % (vs, c), "product": "منتج مختار بسعر %s %s" % (vs, c),
                "points": "%s نقطة" % vs, "free_shipping": "شحن مجاني", "gift": "هدية مفاجئة"}.get(t, t)
    return {"coupon": "%s %s coupon" % (c, vs), "product": "Featured item for %s %s" % (c, vs),
            "points": "%s points" % vs, "free_shipping": "Free shipping", "gift": "Surprise gift"}.get(t, t)


def rule_summary(cfg, lang="zh"):
    """把配置翻成一段人话（OPS-08）。完全由程序生成，因此一定与配置一致。"""
    s = sites().get(resolve_region(cfg.get("region")) or "", {})
    lim = cfg.get("limits") or {}
    tw = cfg.get("time_window") or {}
    rules = cfg.get("gameplay_rules") or {}
    tiers = cfg.get("tiers") or []
    p_sum = sum(t.get("probability", 0) for t in tiers)
    pud, puw, rp = lim.get("per_user_draws"), lim.get("per_user_wins"), lim.get("reset_period")
    if lang == "zh":
        lines = ["%s · %s · %s" % (s.get("name_zh", cfg.get("region")), GAMEPLAYS.get(cfg.get("gameplay"), cfg.get("gameplay")),
                                    "、".join(cfg.get("locales") or []))]
        lines.append("时间：%s 至 %s（%s）" % (fmt_local(tw.get("start")), fmt_local(tw.get("end")), tw.get("timezone")))
        chance = ("每人每天 %s 次基础机会（按 %s 零点重置）" % (pud, tw.get("timezone"))) if rp == "daily" else ("每人整场 %s 次基础机会" % pud)
        win = "不限中奖次数" if puw is None else "整场最多中 %s 次" % puw
        lines.append("次数：%s，%s。" % (chance, win))
        extra = []
        if rules.get("checkin_days_required"):
            extra.append("连续签到 %s 天获得参与资格" % rules["checkin_days_required"])
        if rules.get("group_size"):
            extra.append("%s 人成团开奖" % rules["group_size"])
        if rules.get("leader_bonus_draws"):
            extra.append("团长额外 %s 次机会" % rules["leader_bonus_draws"])
        if rules.get("invite_required"):
            extra.append("邀请满 %s 位好友助力获得参与资格" % rules["invite_required"])
        if rules.get("share_bonus_draws"):
            extra.append("分享后额外 %s 次机会（不计入基础次数）" % rules["share_bonus_draws"])
        if extra:
            lines.append("玩法规则：" + "；".join(extra) + "。")
        for i, t in enumerate(tiers):
            lines.append("第 %d 档：%s，共 %s 份，单次中奖率 %.2f%%" % (i + 1, reward_label(t.get("reward") or {}, "zh"),
                                                              t.get("stock_total"), 100 * t.get("probability", 0)))
        lines.append("未中奖概率 %.2f%%。某档抢光后，本应抽中该档的结果记为未中奖，不会改抽其他档。" % (100 * max(0.0, 1 - p_sum)))
        return "\n".join(lines)
    if lang == "ar":
        # 阿语规则由程序按配置生成（与英文同一套数字），不交给模型翻译，保证和配置一致
        lines = ["مدة الحملة: من %s إلى %s (بتوقيت %s)." % (fmt_local(tw.get("start")), fmt_local(tw.get("end")), tw.get("timezone"))]
        chance = ("عدد المحاولات: %s لكل شخص يوميًا (يتجدد عند منتصف الليل بالتوقيت المحلي)" % pud) if rp == "daily" \
            else ("عدد المحاولات: %s لكل شخص طوال الحملة" % pud)
        win = "دون حد لعدد الجوائز" if puw is None else "الحد الأقصى للجوائز: %s لكل شخص" % puw
        lines.append("%s؛ %s." % (chance, win))
        if rules.get("share_bonus_draws"):
            lines.append("شارِك مرة واحدة لتحصل على محاولات إضافية: %s." % rules["share_bonus_draws"])
        for i, t in enumerate(tiers):
            lines.append("الفئة %d: %s — الكمية الإجمالية %s، واحتمال الفوز %.2f%% لكل محاولة." % (
                i + 1, reward_label(t.get("reward") or {}, "ar"), t.get("stock_total"), 100 * t.get("probability", 0)))
        lines.append("بلا جائزة: %.2f%%. إذا نفدت إحدى الفئات تُحتسب النتيجة «بلا جائزة»، ولا تنتقل أبدًا إلى فئة أخرى." % (100 * max(0.0, 1 - p_sum)))
        return "\n".join(lines)
    lines = []
    lines.append("Runs %s – %s (%s)." % (fmt_local(tw.get("start")), fmt_local(tw.get("end")), tw.get("timezone")))
    chance = ("%s tries per person per day (resets at midnight local time)" % pud) if rp == "daily" else ("%s tries per person for the whole event" % pud)
    win = "no limit on prizes" if puw is None else "up to %s prize%s per person" % (puw, "" if puw == 1 else "s")
    lines.append("%s; %s." % (chance, win))
    if rules.get("share_bonus_draws"):
        lines.append("Share once to unlock %s bonus tr%s." % (rules["share_bonus_draws"], "y" if rules["share_bonus_draws"] == 1 else "ies"))
    for i, t in enumerate(tiers):
        lines.append("Tier %d: %s — %s in total, %.2f%% per try." % (i + 1, reward_label(t.get("reward") or {}, "en"),
                                                                   t.get("stock_total"), 100 * t.get("probability", 0)))
    lines.append("No prize: %.2f%%. If a tier runs out, that result becomes 'no prize' — it never shifts to another tier." % (100 * max(0.0, 1 - p_sum)))
    return "\n".join(lines)
