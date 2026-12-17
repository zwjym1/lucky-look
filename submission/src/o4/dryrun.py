"""在内存里按活动时间模拟参与与发奖。"""

from bisect import bisect_left, bisect_right
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
import math
import random

from . import configlib

MICROSECOND = timedelta(microseconds=1)


def _integer(value, default):
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _ratio(value, default):
    if isinstance(value, bool):
        return default
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return default if math.isnan(result) else min(1.0, max(0.0, result))


def _visits(participants, start, end, span, zone, daily_return, rng):
    """每次到访集中尝试；按活动当地日期逐日排序，内存随用户数增长。"""
    first = sorted((rng.randrange(span), user) for user in range(participants))
    if not daily_return:
        yield from first
        return

    day = start.astimezone(zone).date()
    last_day = end.astimezone(zone).date()
    first_index = 0
    lower = 0
    for offset in range((last_day - day).days + 1):
        today = day + timedelta(days=offset)
        upper = span
        if today < last_day:
            midnight = datetime.combine(today + timedelta(days=1), time.min, zone)
            upper = min(span, (midnight - start) // MICROSECOND)
        if upper > lower:
            stop = bisect_left(first, (upper, -1), lo=first_index)
            visits = first[first_index:stop]
            for index in range(first_index):
                if rng.random() < daily_return:
                    visits.append((rng.randrange(lower, upper), first[index][1]))
            yield from sorted(visits)
            first_index = stop
            lower = upper


def _number(value):
    return int(value) if value == value.to_integral_value() else float(value)


def _warnings(tiers, nominal, actual, reasons, end_label):
    warnings = []
    for tier in tiers:
        prize_id = tier["prize_id"]
        sold_pct = tier["sold_out_at_pct"]
        if sold_pct is not None and sold_pct < 0.5:
            sold_label = tier["sold_out_at"][:16].replace("T", " ")
            warnings.append({"level": "high" if sold_pct < 0.2 else "medium", "code": "early_sellout",
                             "prize_id": prize_id,
                             "message": f"{prize_id} 在 {sold_label}（活动进度 {sold_pct:.1%}）已无库存，"
                                        f"剩余 {1 - sold_pct:.1%} 的活动时间内无法发放该档奖品。"})
        if tier["stock_total"] and tier["issued"] * 2 < tier["stock_total"]:
            left = tier["stock_total"] - tier["issued"]
            warnings.append({"level": "medium", "code": "leftover", "prize_id": prize_id,
                             "message": f"{prize_id} 到 {end_label} 活动结束时预计剩 {left:,} 份"
                                        f"（{left / tier['stock_total']:.1%}）。"})

    if actual < nominal * 0.7:
        warnings.append({"level": "high", "code": "win_rate_gap",
                         "message": f"截至 {end_label}，实际中奖率 {actual:.1%}，低于标称中奖率 "
                                    f"{nominal:.1%} 的七成。"})
    picked = reasons["win"] + reasons["win_limit"] + reasons["sold_out"]
    if picked and reasons["win_limit"] / picked > 0.2:
        limited = reasons["win_limit"]
        warnings.append({"level": "medium", "code": "win_limit_heavy",
                         "message": f"截至 {end_label}，抽中档位的 {picked:,} 次参与中有 {limited:,} 次"
                                    f"（{limited / picked:.1%}）已达到个人中奖上限。"})

    if all(tier["sold_out_at_pct"] is not None for tier in tiers):
        last = max(tiers, key=lambda tier: tier["sold_out_at_pct"])
        if last["sold_out_at_pct"] <= 0.75:
            sold_label = last["sold_out_at"][:16].replace("T", " ")
            warnings.append({"level": "high", "code": "none_left",
                             "message": f"最后一档在 {sold_label}（活动进度 {last['sold_out_at_pct']:.1%}）"
                                        "已无库存，活动最后 25% 时间内无奖品可发。"})

    return warnings or [{"level": "ok", "message": "未发现明显风险"}]


def run(config, participants=10000, draws_per_user=None, daily_return=0.5, seed=42):
    """模拟已校验的配置。参与次数只统计引擎会接受的基础参与。"""
    cfg = configlib.parse_runtime(config)
    participants = min(200000, max(100, _integer(participants, 10000)))
    draws_per_user = min(20, max(1, _integer(draws_per_user, cfg["per_user_draws"])))
    draws_per_visit = min(draws_per_user, cfg["per_user_draws"])
    daily_return = _ratio(daily_return, 0.5)
    seed = _integer(seed, 42)

    start = cfg["start"].astimezone(timezone.utc)
    end = cfg["end"].astimezone(timezone.utc)
    span = (end - start) // MICROSECOND
    zone = configlib.zone(cfg["timezone"]) or cfg["start"].tzinfo
    return_rate = daily_return if cfg["reset_period"] == "daily" else 0
    win_limit = cfg["per_user_wins"]
    stocks = [tier["stock_total"] for tier in cfg["tiers"]]
    remaining = stocks.copy()
    sold_at = [0 if stock == 0 else None for stock in stocks]
    cumulative = []
    nominal = 0.0
    for tier in cfg["tiers"]:
        nominal += tier["probability"]
        cumulative.append(nominal)

    ticks = [span * i // 24 for i in range(25)]
    inventory = [[stock] for stock in stocks]
    tick = 1
    reasons = dict.fromkeys(("win", "miss", "win_limit", "sold_out"), 0)
    user_wins = [0] * participants
    select = random.Random(seed).random
    arrivals = random.Random(seed ^ 0x9E3779B9)
    for when, user in _visits(participants, start, end, span, zone, return_rate, arrivals):
        while tick < len(ticks) and ticks[tick] < when:
            for series, stock in zip(inventory, remaining):
                series.append(stock)
            tick += 1
        wins = user_wins[user]
        for _ in range(draws_per_visit):
            index = bisect_right(cumulative, select())
            if index == len(stocks):
                reasons["miss"] += 1
            elif win_limit is not None and wins >= win_limit:
                reasons["win_limit"] += 1
            elif not remaining[index]:
                reasons["sold_out"] += 1
            else:
                remaining[index] -= 1
                if remaining[index] == 0:
                    sold_at[index] = when
                reasons["win"] += 1
                wins += 1
        user_wins[user] = wins

    for series, stock in zip(inventory, remaining):
        series.extend([stock] * (len(ticks) - tick))

    def iso(when):
        return (start + timedelta(microseconds=when)).astimezone(zone).isoformat()

    tiers = []
    cost_by_currency = {}
    points_issued = Decimal(0)
    for tier, stock, left, sold in zip(config["tiers"], stocks, remaining, sold_at):
        issued = stock - left
        reward = tier.get("reward") or {}
        reward_type = reward.get("type")
        cost = None
        if reward_type in ("coupon", "product") and reward.get("currency"):
            currency = reward["currency"]
            amount = Decimal(str(reward["value"])) * issued
            cost = {"currency": currency, "amount": _number(amount)}
            cost_by_currency[currency] = cost_by_currency.get(currency, Decimal(0)) + amount
        elif reward_type == "points":
            points_issued += Decimal(str(reward["value"])) * issued
        tiers.append({"prize_id": tier["prize_id"], "stock_total": stock, "issued": issued,
                      "sell_through": issued / stock if stock else 0.0,
                      "sold_out_at": iso(sold) if sold is not None else None,
                      "sold_out_at_pct": sold / span if sold is not None else None,
                      "cost": cost})

    attempts = sum(reasons.values())
    actual = reasons["win"] / attempts
    nominal = min(1.0, nominal)
    return {
        "params": {"participants": participants, "draws_per_user": draws_per_user, "daily_return": daily_return,
                   "seed": seed, "share_bonus_counted": False},
        "totals": {"attempts": attempts, "wins": reasons["win"], "nominal_win_rate": nominal,
                   "actual_win_rate": actual, "reasons": reasons},
        "tiers": tiers,
        "cost_by_currency": {currency: _number(amount) for currency, amount in cost_by_currency.items()},
        "points_issued": _number(points_issued),
        "curve": {"t": [iso(tick) for tick in ticks],
                  "remaining": {tier["prize_id"]: series for tier, series in zip(tiers, inventory)}},
        "warnings": _warnings(tiers, nominal, actual, reasons, iso(span)[:16].replace("T", " ")),
    }
