# -*- coding: utf-8 -*-
"""消费者页使用的公开活动信息（生效活动和运营预览共用）。不含任何用户数据。"""
from datetime import datetime, timezone

from . import configlib as C
from . import style

def catalog_looks():
    return style.items()


def build(cfg, issued=None, preview=False):
    conf = C.parse_runtime(cfg)
    now = datetime.now(timezone.utc)
    status = "not_started" if now < conf["start"] else "ended" if now > conf["end"] else "open"
    issued = issued or {}
    tiers = []
    for t in cfg.get("tiers", []):
        st = issued.get(t["prize_id"], {"issued": 0, "stock_total": t["stock_total"]})
        tiers.append({"prize_id": t["prize_id"], "probability": t["probability"], "stock_total": st["stock_total"],
                      "remaining": max(0, st["stock_total"] - st["issued"]), "reward": t.get("reward"),
                      "i18n": t.get("i18n"), "display": t.get("display"), "usage": t.get("usage")})
    lim = cfg.get("limits") or {"per_user_draws": conf["per_user_draws"], "per_user_wins": conf["per_user_wins"],
                                "reset_period": conf["reset_period"]}
    out = {"status": status, "preview": preview, "server_time": now.isoformat(), "activity_id": conf["activity_id"],
           "region": cfg.get("region"), "gameplay": cfg.get("gameplay"), "locales": cfg.get("locales") or ["en"],
           "default_locale": cfg.get("default_locale") or "en", "time_window": cfg.get("time_window"),
           "limits": lim, "gameplay_rules": cfg.get("gameplay_rules") or {}, "tiers": tiers,
           "copy": cfg.get("copy") or {}, "no_prize": cfg.get("no_prize") or {}, "theme": cfg.get("theme") or {},
           "catalog": catalog_looks(),
           "daily_theme": {k: v for k, v in style.daily_theme(conf["start"], conf["timezone"], now).items()
                           if not k.startswith("day_")}}
    if cfg.get("region"):
        out["rules_summary"] = {"en": C.rule_summary(cfg, "en"), "zh": C.rule_summary(cfg, "zh")}
    return out
