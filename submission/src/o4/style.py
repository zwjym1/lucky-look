# -*- coding: utf-8 -*-
"""「搭出好运」的品味线：商品目录、搭配评分（公开规则，与中奖概率无关）。

评分 = 配色 40 + 场合 40 + 大促单品 20，全部由商品目录里的颜色和标签计算，同样的搭配永远同样的分。
"""
import csv
import os

from . import configlib as C

SLOTS = ("top", "shoes", "acc")
DEPT_CATEGORY = {"F": "女装", "M": "男装"}  # 逛女装 / 逛男装；不传或 N = 全部
SLOT_OF = {"女装": "top", "男装": "top", "鞋履": "shoes", "箱包配饰": "acc"}
NEUTRAL = {"燕麦色", "浅灰", "象牙白", "藏青", "焦糖"}
FAMILY = {"浅粉": "pastel", "薰衣草紫": "pastel", "雾霾蓝": "pastel", "墨绿": "deep", "酒红": "deep", "芥末黄": "warm", "焦糖": "warm"}
OCCASIONS = ["通勤", "约会", "派对", "出行", "度假", "街头", "商务休闲", "海边"]
OCC_EN = {"通勤": "commuting", "约会": "date night", "派对": "parties", "出行": "travel", "度假": "holidays",
          "街头": "street style", "商务休闲": "smart casual", "海边": "the beach"}
PROMO = {"大促爆款", "限时低价", "新品"}
# 每日穿搭主题：按活动当地日期轮换（只挑目录里覆盖足够的场合）。只决定"今日主题榜"，不改变搭配分公式，与奖品和概率无关。
THEME_ROTATION = ["约会", "通勤", "出行", "派对", "度假", "街头"]
OCC_AR = {"通勤": "العمل", "约会": "موعد", "派对": "حفلة", "出行": "السفر", "度假": "العطلة", "街头": "أسلوب الشارع",
          "商务休闲": "عمل كاجوال", "海边": "الشاطئ"}
THEME_MIN_HITS = 2
SWATCH = {"墨绿": "#2F5D4A", "藏青": "#1F2D4D", "燕麦色": "#D9C8A9", "浅粉": "#F2C6CF", "薰衣草紫": "#B9A6D9",
          "浅灰": "#C8CACC", "酒红": "#7A2335", "焦糖": "#A8672F", "雾霾蓝": "#8FA6BD", "象牙白": "#F3EDE0", "芥末黄": "#D4A72C"}

_ITEMS = None


def items():
    global _ITEMS
    if _ITEMS is None:
        out = {}
        with open(os.path.join(C.DATA_DIR, "catalog.csv"), encoding="utf-8") as f:
            for r in csv.DictReader(f):
                slot = SLOT_OF.get(r["category"])
                if slot:
                    out[r["item_id"]] = {"id": r["item_id"], "slot": slot, "category": r["category"], "name_en": r["name_en"], "name_zh": r["name_zh"],
                                         "color": r["color"], "swatch": SWATCH.get(r["color"], "#CCCCCC"),
                                         "price_usd": r["price_usd"], "tags": r["tags"].split("|")}
        _ITEMS = out
    return _ITEMS


def daily_theme(start, tzname, now=None):
    """活动当地日期 → 今日主题 {key, zh, en, ar, date, day_start_utc, day_end_utc}。活动开始前按第一天算。"""
    from datetime import datetime, timedelta, timezone
    z = C.zone(tzname) or start.tzinfo or timezone.utc
    now = now or datetime.now(timezone.utc)
    day = max(now.astimezone(z).date(), start.astimezone(z).date())
    key = THEME_ROTATION[(day - start.astimezone(z).date()).days % len(THEME_ROTATION)]
    d0 = datetime(day.year, day.month, day.day, tzinfo=z)
    return {"key": key, "zh": key, "en": OCC_EN.get(key, key), "ar": OCC_AR.get(key, key), "date": day.isoformat(),
            "min_hits": THEME_MIN_HITS, "day_start_utc": d0.astimezone(timezone.utc).replace(microsecond=0).isoformat(),
            "day_end_utc": (d0 + timedelta(days=1)).astimezone(timezone.utc).replace(microsecond=0).isoformat()}


def theme_hits(ids, theme):
    """这套搭配里有几件切合今日主题（带该场合标签，或标为"百搭"）。"""
    its = [items().get(i) for i in ids if i]
    return sum(1 for x in its if x and (theme in x["tags"] or "百搭" in x["tags"]))


def by_slot(slot):
    return [i for i, it in items().items() if it["slot"] == slot]


def score(ids):
    """返回 {"total", "parts": [{"key","points","max","why_zh","why_en"}]}；搭配不满 3 件返回 None。"""
    its = [items().get(i) for i in ids]
    if len(its) != 3 or not all(its):
        return None
    colors = [x["color"] for x in its]
    acc = [c for c in colors if c not in NEUTRAL]
    fams = {FAMILY.get(c, c) for c in acc}
    if len(set(colors)) == 1:
        c, zh, en = 30, "全身同色，干净但略单调", "One colour head to toe: clean but a little flat"
    elif not acc:
        c, zh, en = 34, "全中性色，稳妥耐看", "All neutrals: easy and polished"
    elif len(acc) == 1:
        c, zh, en = 40, "中性色打底，一处亮色点睛", "Neutrals with one pop of colour"
    elif len(fams) == 1:
        c, zh, en = 32, "亮色来自同一色系，彼此呼应", "Accents from one colour family"
    elif len(acc) == 2:
        c, zh, en = 22, "两处亮色在抢戏", "Two accents compete for attention"
    else:
        c, zh, en = 14, "三处亮色，略显杂乱", "Three accents: a bit busy"
    best, occ = 0, ""
    for o in OCCASIONS:
        n = sum(1 for x in its if o in x["tags"] or "百搭" in x["tags"])
        if n > best:
            best, occ = n, o
    seasons = {t for x in its for t in x["tags"] if t in ("春夏", "秋冬")}
    s = (30 if best >= 3 else 18 if best == 2 else 8) + (0 if len(seasons) > 1 else 10)
    szh = ("三件都适合%s" % occ if best >= 3 else "两件适合%s" % occ if best == 2 else "三件的场合各不相同")
    sen = ("All three work for %s" % OCC_EN.get(occ, occ) if best >= 3 else "Two pieces work for %s" % OCC_EN.get(occ, occ)
           if best == 2 else "Each piece suits a different occasion")
    if len(seasons) > 1:
        szh += "；春夏和秋冬单品混搭"
        sen += "; spring and winter pieces mixed"
    pn = sum(1 for x in its if PROMO & set(x["tags"]))
    p = min(20, pn * 7)
    return {"total": c + s + p, "parts": [
        {"key": "colour", "points": c, "max": 40, "why_zh": zh, "why_en": en},
        {"key": "occasion", "points": s, "max": 40, "why_zh": szh, "why_en": sen},
        {"key": "event", "points": p, "max": 20, "why_zh": "%d 件是大促热门单品" % pn,
         "why_en": "%d event favourite%s" % (pn, "" if pn == 1 else "s")}]}
