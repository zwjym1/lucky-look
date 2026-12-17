# -*- coding: utf-8 -*-
"""上线前预演验收。运行 python tools/test_dryrun.py。"""
import copy
import json
import random
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))

from o4 import dryrun  # noqa: E402
from o4.engine import Engine  # noqa: E402


def activity(stock=100, draws=1, wins=None, daily=False):
    """沿用完整示例，只替换本用例关注的字段。"""
    cfg = json.loads((SRC / "data" / "demo_activity.json").read_text(encoding="utf-8"))
    cfg["activity_id"] = "dryrun_test"
    cfg["time_window"] = {
        "start": "2026-12-01T00:00:00+00:00",
        "end": "2026-12-05T23:59:59+00:00",
        "timezone": "UTC",
    }
    cfg["limits"] = {
        "per_user_draws": draws,
        "per_user_wins": wins,
        "reset_period": "daily" if daily else "none",
    }
    cfg["tiers"] = [copy.deepcopy(cfg["tiers"][0])]
    cfg["tiers"][0].update(probability=1.0, stock_total=stock)
    cfg["gameplay_rules"] = {"share_bonus_draws": 5}
    return cfg


def timestamps(root):
    """包括目录、数据库和 WAL 等文件，比较前后纳秒级修改时间。"""
    if not root.exists():
        return None
    return {
        str(path.relative_to(root)): path.stat().st_mtime_ns
        for path in [root] + list(root.rglob("*"))
    }


class DryRunTests(unittest.TestCase):
    def test_stock_exhaustion_and_sellout_time(self):
        result = dryrun.run(activity(), participants=300, draws_per_user=1, seed=42)
        self.assertEqual(result["totals"]["attempts"], 300)
        self.assertEqual(result["tiers"][0]["issued"], 100)
        self.assertEqual(result["totals"]["reasons"]["sold_out"], 200)
        self.assertAlmostEqual(result["tiers"][0]["sold_out_at_pct"], 1 / 3, delta=0.05)
        self.assertIsNotNone(result["tiers"][0]["sold_out_at"])

    def test_lifetime_win_limit_consumes_remaining_chances(self):
        result = dryrun.run(activity(stock=10000, draws=3, wins=1), participants=100)
        self.assertEqual(result["totals"]["attempts"], 300)
        self.assertEqual(result["totals"]["wins"], 100)
        self.assertEqual(result["totals"]["reasons"]["win_limit"], 200)
        self.assertFalse(result["params"]["share_bonus_counted"])

    def test_daily_reset_adds_draws_but_keeps_lifetime_win_limit(self):
        cfg = activity(stock=10000, draws=2, wins=1)
        once = dryrun.run(cfg, participants=100, daily_return=1)
        cfg["limits"]["reset_period"] = "daily"
        daily = dryrun.run(cfg, participants=100, daily_return=1)
        self.assertGreater(daily["totals"]["attempts"], once["totals"]["attempts"])
        self.assertEqual(daily["totals"]["wins"], 100)
        self.assertEqual(
            daily["totals"]["reasons"]["win_limit"], daily["totals"]["attempts"] - 100
        )
        no_return = dryrun.run(cfg, participants=100, daily_return=0)
        self.assertEqual(no_return["totals"]["attempts"], once["totals"]["attempts"])

    def test_attempts_beyond_available_chances_are_excluded(self):
        result = dryrun.run(activity(stock=10000, draws=1), participants=100, draws_per_user=3)
        self.assertEqual(result["totals"]["attempts"], 100)
        self.assertEqual(sum(result["totals"]["reasons"].values()), 100)

    def test_matches_real_engine_stock_limit(self):
        cfg = activity(stock=50)
        now = datetime.now(timezone.utc)
        cfg["time_window"].update(
            start=(now - timedelta(days=1)).isoformat(),
            end=(now + timedelta(days=1)).isoformat(),
        )
        with tempfile.TemporaryDirectory(prefix="o4-dryrun-engine-") as folder:
            engine = Engine(str(Path(folder) / "engine.sqlite3"))
            try:
                engine.reset(cfg)
                for user in range(80):
                    status, _ = engine.draw("test_" + str(user))
                    self.assertEqual(status, 200)
                live_issued = engine.stats()["tiers"][0]["issued"]
            finally:
                engine.db.close()
        result = dryrun.run(cfg, participants=80, draws_per_user=1)
        self.assertEqual(live_issued, 50)
        self.assertEqual(result["tiers"][0]["issued"], live_issued)

    def test_sold_out_tier_does_not_fall_back(self):
        cfg = activity(stock=0)
        second = copy.deepcopy(cfg["tiers"][0])
        second.update(prize_id="SECOND", probability=0, stock_total=1000)
        cfg["tiers"].append(second)
        result = dryrun.run(cfg, participants=100)
        self.assertEqual(result["totals"]["wins"], 0)
        self.assertEqual(result["totals"]["reasons"]["sold_out"], 100)
        self.assertEqual(result["tiers"][1]["issued"], 0)

    def test_repeatability_input_and_global_random_unchanged(self):
        cfg = activity(stock=1000, draws=3)
        cfg["tiers"][0]["probability"] = 0.35
        original = copy.deepcopy(cfg)
        random_before = random.getstate()
        first = dryrun.run(cfg, participants=1000, seed=123)
        second = dryrun.run(cfg, participants=1000, seed=123)
        self.assertEqual(first, second)
        self.assertEqual(cfg, original)
        self.assertEqual(random.getstate(), random_before)

    def test_curve_has_25_monotonic_inventory_samples(self):
        cfg = activity()
        result = dryrun.run(cfg, participants=300)
        curve = result["curve"]
        self.assertEqual(len(curve["t"]), 25)
        self.assertEqual(curve["t"], sorted(curve["t"]))
        values = curve["remaining"][cfg["tiers"][0]["prize_id"]]
        self.assertEqual(len(values), 25)
        self.assertEqual(values[0], 100)
        self.assertEqual(values[-1], 0)
        self.assertEqual(values, sorted(values, reverse=True))

    def test_costs_and_points_use_reward_values(self):
        cfg = activity(stock=10000)
        cfg["tiers"][0]["reward"] = {"type": "coupon", "currency": "USD", "value": 12.5}
        result = dryrun.run(cfg, participants=100)
        self.assertEqual(result["cost_by_currency"], {"USD": 1250})
        self.assertEqual(result["tiers"][0]["cost"], {"currency": "USD", "amount": 1250})
        cfg["tiers"][0]["reward"] = {"type": "points", "value": 75}
        result = dryrun.run(cfg, participants=100)
        self.assertEqual(result["points_issued"], 7500)
        self.assertEqual(result["cost_by_currency"], {})

    def test_runtime_and_database_untouched(self):
        cfg = activity(stock=1000, draws=3)
        runtime_before = timestamps(SRC / "runtime")
        with tempfile.TemporaryDirectory(prefix="o4-dryrun-effects-") as folder:
            root = Path(folder)
            engine = Engine(str(root / "untouched.sqlite3"))
            try:
                engine.reset(cfg)
                files_before = timestamps(root)
                with mock.patch.object(Engine, "draw", side_effect=AssertionError("dryrun 调用了真实发奖")):
                    dryrun.run(cfg, participants=100)
                self.assertEqual(timestamps(root), files_before)
                self.assertEqual(engine.stats()["total_draws"], 0)
            finally:
                engine.db.close()
        self.assertEqual(timestamps(SRC / "runtime"), runtime_before)

    def test_10000_users_three_draws_under_1_5_seconds(self):
        cfg = activity(stock=100000, draws=3)
        started = time.perf_counter()
        result = dryrun.run(cfg, participants=10000, draws_per_user=3)
        elapsed = time.perf_counter() - started
        self.assertEqual(result["totals"]["attempts"], 30000)
        self.assertLess(elapsed, 1.5, "10000 × 3 用时 %.3f 秒" % elapsed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
