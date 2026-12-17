# -*- coding: utf-8 -*-
"""AI 造型师点评：搭配凑齐后，用一两句话点评这套 Look，并给一个改进建议。

- 只评价衣服本身，不提身材、性别、年龄、宗教、民族；不提奖品、优惠券、中奖；不出现数字和品牌。
- 模型输出先过检查，不合格就换成规则模板；模型不可用时同样用模板，发奖与页面不受影响。
- 同一套搭配只生成一次（缓存在 looks 表）。
"""
import json
import re

from .. import style
from . import llm, pipeline

SYSTEM = """You are a friendly fashion stylist inside a promo mini-game of a FICTIONAL fashion platform.
The shopper built an outfit from three catalog pieces. Write in the requested language:
- "comment": one or two warm, specific sentences about how the pieces work together (colours, textures, occasion).
- "tip": one short, practical suggestion to style it even better (e.g. how to wear or layer it).
Rules: talk only about the clothes. Never mention body shape, weight, gender, age, religion, ethnicity or nationality.
Never mention prizes, coupons, winning, discounts or prices. No digits. No brand names. No emoji. Max 160 characters each.
Output ONE JSON object: {"comment": "...", "tip": "..."}"""

BANNED = re.compile(r"\b(body|figure|slim|curvy|weight|fat|thin|girl|boy|lady|gentleman|age|young|old|coupon|prize|win|won|"
                    r"discount|price)\b|身材|胖|瘦|男生|女生|年龄|奖|券|折扣|价格|جائزة|قسيمة|خصم|سعر|وزن|جسم", re.I)

TEMPLATES = {
    "en": {"colour": {40: "A neutral base with one pop of colour: the eye knows exactly where to look.",
                      34: "All-neutral and easy to wear: a calm, polished look.",
                      32: "Your accent colours come from one family, so the look feels planned.",
                      30: "One colour head to toe reads clean and confident.",
                      22: "Two bright pieces are competing a little for attention.",
                      14: "Three bold colours make a playful, high-energy look."},
           "tip_low": "Try swapping one bright piece for a neutral to let the other shine.",
           "tip_ok": "Roll the sleeves or tuck the top loosely to add an easy, styled finish."},
    "zh": {"colour": {40: "中性色打底再加一处亮色，视线一下就有了焦点。", 34: "全身中性色，安静又耐看。",
                      32: "亮色来自同一色系，整套看起来很有章法。", 30: "全身同色，干净利落。",
                      22: "两件亮色单品在互相抢戏。", 14: "三种亮色撞在一起，热闹又俏皮。"},
           "tip_low": "试着把其中一件亮色换成中性色，让另一件更突出。", "tip_ok": "把袖口挽起或上衣松松塞进去，会更有造型感。"},
    "ar": {"colour": {40: "قاعدة محايدة مع لمسة لون واحدة: إطلالة واضحة ومتوازنة.", 34: "ألوان محايدة بالكامل: إطلالة هادئة وأنيقة.",
                      32: "الألوان من عائلة واحدة، فتبدو الإطلالة مدروسة.", 30: "لون واحد من الرأس إلى القدم: إطلالة نظيفة وواثقة.",
                      22: "قطعتان بألوان زاهية تتنافسان على الانتباه.", 14: "ثلاثة ألوان جريئة تمنح إطلالة مرحة ومليئة بالطاقة."},
           "tip_low": "جرّب استبدال قطعة زاهية بأخرى محايدة لتبرز القطعة الأخرى.", "tip_ok": "اثنِ الأكمام أو أدخل الجزء العلوي بشكل فضفاض لمظهر أنيق."},
}


def _ok(s):
    return isinstance(s, str) and 0 < len(s.strip()) <= 220 and not pipeline._digits(s) and not pipeline._bad(s) and not BANNED.search(s)


def template(look_ids, locale):
    sc = style.score(look_ids)
    t = TEMPLATES.get(locale.split("-")[0]) or TEMPLATES["en"]
    c = sc["parts"][0]["points"] if sc else 34
    return {"comment": t["colour"].get(c, t["colour"][34]), "tip": t["tip_low"] if sc and sc["total"] < 70 else t["tip_ok"],
            "source": "template"}


def review(look_ids, locale):
    """返回 {"comment", "tip", "source": "ai"|"template", "model"?}。"""
    if not llm.configured():
        return template(look_ids, locale)
    items = [style.items()[i] for i in look_ids]
    facts = {"language": locale, "pieces": [{"name": it["name_en"], "colour": it["color"], "tags": it["tags"]} for it in items],
             "score_notes": [p["why_en"] for p in (style.score(look_ids) or {"parts": []})["parts"]]}
    rec = llm.Recorder()
    try:
        out, _ = llm.chat_json(SYSTEM, json.dumps(facts, ensure_ascii=False), rec, "stylist", temperature=0.7, max_tokens=400,
                               timeout=15, retries=1)
    except (llm.LLMUnavailable, ValueError):
        return template(look_ids, locale)
    if _ok(out.get("comment")) and _ok(out.get("tip")):
        return {"comment": out["comment"].strip(), "tip": out["tip"].strip(), "source": "ai",
                "model": rec.calls[-1]["model"] if rec.calls else None}
    return template(look_ids, locale)
