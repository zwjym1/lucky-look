# -*- coding: utf-8 -*-
"""发奖引擎：一次参与 = 一个 SQLite 事务。

并发正确性的三道保险（详见方案报告第 4 章）：
  1. 进程内互斥锁 self._lock：同一进程内所有写操作串行，同一用户的连点不可能同时读到相同的"已用次数"。
  2. SQLite `BEGIN IMMEDIATE` 事务：读次数 → 判档位 → 扣库存 → 记次数 → 记流水 → 更新统计，要么全部生效，
     要么全部回滚；IMMEDIATE 在事务开始时就拿到写锁，多进程共享同一个数据库文件时同样串行。
  3. 条件扣减 `UPDATE ... SET issued = issued + 1 WHERE issued < stock_total`：即使绕过前两道，数据库层也不会超发。
统计（issued / total_draws / unique_users）与流水在同一个事务里更新，因此任何时刻都与实际发放严格相等。
请求带 request_id 时按 (activity, user, request_id) 幂等：网络中断后重试，只会拿到第一次的真实结果，不会重复扣次数。
"""
import json
import random
import secrets
import sqlite3
import threading
from datetime import datetime, timezone

from . import configlib, style

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
CREATE TABLE IF NOT EXISTS activities (
  activity_id TEXT PRIMARY KEY, config_json TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tiers (
  activity_id TEXT NOT NULL, prize_id TEXT NOT NULL, idx INTEGER NOT NULL,
  probability REAL NOT NULL, stock_total INTEGER NOT NULL, issued INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (activity_id, prize_id), CHECK (issued <= stock_total));
CREATE TABLE IF NOT EXISTS users (
  activity_id TEXT NOT NULL, user_id TEXT NOT NULL,
  period_key TEXT NOT NULL, used_in_period INTEGER NOT NULL DEFAULT 0,
  draws_total INTEGER NOT NULL DEFAULT 0, wins INTEGER NOT NULL DEFAULT 0,
  bonus_granted INTEGER NOT NULL DEFAULT 0, bonus_used INTEGER NOT NULL DEFAULT 0,
  share_claimed INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (activity_id, user_id));
CREATE TABLE IF NOT EXISTS draws (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, activity_id TEXT NOT NULL, user_id TEXT NOT NULL,
  request_id TEXT, prize_id TEXT, reason TEXT NOT NULL, remaining INTEGER NOT NULL,
  look_item TEXT, created_at TEXT NOT NULL,
  UNIQUE (activity_id, user_id, request_id));
CREATE INDEX IF NOT EXISTS draws_user ON draws (activity_id, user_id);
CREATE TABLE IF NOT EXISTS counters (
  activity_id TEXT PRIMARY KEY, total_draws INTEGER NOT NULL DEFAULT 0, unique_users INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS looks (
  activity_id TEXT NOT NULL, user_id TEXT NOT NULL, share_code TEXT NOT NULL UNIQUE,
  score INTEGER, look_key TEXT, stylist_json TEXT, updated_at TEXT NOT NULL,
  PRIMARY KEY (activity_id, user_id));
CREATE TABLE IF NOT EXISTS votes (
  activity_id TEXT NOT NULL, share_code TEXT NOT NULL, voter_id TEXT NOT NULL, choice TEXT NOT NULL,
  created_at TEXT NOT NULL, PRIMARY KEY (activity_id, share_code, voter_id));
"""
MIGRATIONS = ["ALTER TABLE draws ADD COLUMN picked TEXT"]

def _load_looks():
    return {slot: style.by_slot(slot) for slot in style.SLOTS}


class Closed(Exception):
    """活动不在开放时间内（403）。"""


class Engine(object):
    def __init__(self, db_path):
        self.db_path = db_path
        self.db = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None, timeout=30)
        self.db.executescript(SCHEMA)
        for m in MIGRATIONS:
            try:
                self.db.execute(m)
            except sqlite3.OperationalError:
                pass  # 列已存在
        self._lock = threading.Lock()
        self.rng = random.SystemRandom()
        self.looks = _load_looks()
        self._live = None       # 当前生效活动的运行时配置（parse_runtime 的结果）
        self._live_cfg = None   # 当前生效活动的完整配置
        row = self.db.execute("SELECT v FROM meta WHERE k='live'").fetchone()
        if row:
            got = self.db.execute("SELECT config_json FROM activities WHERE activity_id=?", (row[0],)).fetchone()
            if got:
                cfg = json.loads(got[0])
                self._live, self._live_cfg = configlib.parse_runtime(cfg), cfg

    # ------------------------------------------------------------------ 活动管理
    @property
    def live(self):
        return self._live

    @property
    def live_config(self):
        return self._live_cfg

    def reset(self, cfg):
        """用一份配置替换当前活动，并清空这场活动的全部记录（/api/reset 语义）。"""
        conf = configlib.parse_runtime(cfg)
        aid = conf["activity_id"]
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                for tbl in ("tiers", "users", "draws", "counters", "activities", "looks", "votes"):
                    self.db.execute("DELETE FROM %s WHERE activity_id=?" % tbl, (aid,))
                self._insert_activity(conf, cfg)
                self.db.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('live', ?)", (aid,))
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
            self._live, self._live_cfg = conf, cfg
        return conf

    def _insert_activity(self, conf, cfg):
        aid = conf["activity_id"]
        self.db.execute("INSERT INTO activities (activity_id, config_json, updated_at) VALUES (?, ?, ?)",
                        (aid, json.dumps(cfg, ensure_ascii=False), _now()))
        self.db.executemany("INSERT INTO tiers (activity_id, prize_id, idx, probability, stock_total, issued) "
                            "VALUES (?, ?, ?, ?, ?, 0)",
                            [(aid, t["prize_id"], i, t["probability"], t["stock_total"]) for i, t in enumerate(conf["tiers"])])
        self.db.execute("INSERT INTO counters (activity_id, total_draws, unique_users) VALUES (?, 0, 0)", (aid,))

    def publish(self, cfg):
        """运营确认后生效。activity_id 已存在 → 进行中修改：保留已发放数量与用户记录；否则新建活动。"""
        conf = configlib.parse_runtime(cfg)
        aid = conf["activity_id"]
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                exists = self.db.execute("SELECT 1 FROM activities WHERE activity_id=?", (aid,)).fetchone()
                if not exists:
                    self._insert_activity(conf, cfg)
                    mode = "created"
                else:
                    old = {r[0]: r[1] for r in self.db.execute(
                        "SELECT prize_id, issued FROM tiers WHERE activity_id=?", (aid,))}
                    new_ids = {t["prize_id"] for t in conf["tiers"]}
                    for pid, issued in old.items():
                        if pid not in new_ids and issued > 0:
                            raise ValueError("档位 %s 已发放 %d 份，进行中的活动不能删除它" % (pid, issued))
                    for i, t in enumerate(conf["tiers"]):
                        issued = old.get(t["prize_id"], 0)
                        if t["stock_total"] < issued:
                            raise ValueError("档位 %s 已发放 %d 份，库存不能改成 %d" % (t["prize_id"], issued, t["stock_total"]))
                        self.db.execute(
                            "INSERT INTO tiers (activity_id, prize_id, idx, probability, stock_total, issued) "
                            "VALUES (?, ?, ?, ?, ?, 0) ON CONFLICT (activity_id, prize_id) DO UPDATE SET "
                            "idx=excluded.idx, probability=excluded.probability, stock_total=excluded.stock_total",
                            (aid, t["prize_id"], i, t["probability"], t["stock_total"]))
                    for pid in set(old) - new_ids:
                        self.db.execute("DELETE FROM tiers WHERE activity_id=? AND prize_id=?", (aid, pid))
                    self.db.execute("UPDATE activities SET config_json=?, updated_at=? WHERE activity_id=?",
                                    (json.dumps(cfg, ensure_ascii=False), _now(), aid))
                    mode = "updated_in_place"
                self.db.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('live', ?)", (aid,))
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
            self._live, self._live_cfg = conf, cfg
        return mode

    # ------------------------------------------------------------------ 一次参与
    def _period_key(self, conf, now_utc):
        if conf["reset_period"] != "daily":
            return "all"
        z = configlib.zone(conf.get("timezone")) or conf["start"].tzinfo
        return now_utc.astimezone(z).date().isoformat()

    def _remaining(self, conf, u, pkey):
        used = u["used_in_period"] if u and u["period_key"] == pkey else 0
        base_left = max(0, conf["per_user_draws"] - used)
        bonus_left = max(0, (u["bonus_granted"] - u["bonus_used"]) if u else 0)
        return base_left, bonus_left

    def draw(self, user_id, request_id=None, dept=None):
        """返回 (HTTP 状态码, 响应体)。dept（可选，F=女装 / M=男装 / 其他=全部）只决定掉落哪个分区的上装候选，与奖品、概率无关。"""
        with self._lock:
            conf = self._live
            if conf is None:
                return 403, {"error": "no_activity", "message": "当前没有生效的活动"}
            aid = conf["activity_id"]
            if request_id is not None:
                prev = self.db.execute(
                    "SELECT prize_id, remaining, look_item, seq, reason FROM draws "
                    "WHERE activity_id=? AND user_id=? AND request_id=?", (aid, user_id, request_id)).fetchone()
                if prev:
                    return 200, self._result(conf, prev[0], prev[1], prev[2], prev[3], prev[4], request_id, replayed=True)
            now = datetime.now(timezone.utc)
            if now < conf["start"]:
                return 403, {"error": "not_started", "message": "活动还没开始", "starts_at": conf["start"].isoformat()}
            if now > conf["end"]:
                return 403, {"error": "ended", "message": "活动已结束", "ended_at": conf["end"].isoformat()}
            pkey = self._period_key(conf, now)
            self.db.execute("BEGIN IMMEDIATE")
            try:
                r = self.db.execute(
                    "SELECT period_key, used_in_period, draws_total, wins, bonus_granted, bonus_used "
                    "FROM users WHERE activity_id=? AND user_id=?", (aid, user_id)).fetchone()
                u = dict(zip(("period_key", "used_in_period", "draws_total", "wins", "bonus_granted", "bonus_used"), r)) if r else None
                base_left, bonus_left = self._remaining(conf, u, pkey)
                if base_left + bonus_left <= 0:
                    self.db.execute("ROLLBACK")
                    return 429, {"error": "no_chances_left", "remaining_chances": 0,
                                 "message": "今天的机会用完了" if conf["reset_period"] == "daily" else "机会已用完"}
                tier, reason = self._pick(conf), "miss"
                wins = u["wins"] if u else 0
                if tier is not None:
                    if conf["per_user_wins"] is not None and wins >= conf["per_user_wins"]:
                        tier, reason = None, "win_limit"      # 已达中奖上限：照常消耗机会，不中奖
                    else:
                        cur = self.db.execute(
                            "UPDATE tiers SET issued = issued + 1 "
                            "WHERE activity_id=? AND prize_id=? AND issued < stock_total", (aid, tier["prize_id"]))
                        if cur.rowcount != 1:
                            tier, reason = None, "sold_out"   # 该档已抢光：不回落到其他档
                        else:
                            reason = "win"
                used = (u["used_in_period"] if u and u["period_key"] == pkey else 0)
                bonus_used = u["bonus_used"] if u else 0
                if base_left > 0:
                    used += 1
                else:
                    bonus_used += 1
                new_user = u is None or u["draws_total"] == 0
                self.db.execute(
                    "INSERT INTO users (activity_id, user_id, period_key, used_in_period, draws_total, wins, bonus_used) "
                    "VALUES (?, ?, ?, ?, 1, ?, ?) ON CONFLICT (activity_id, user_id) DO UPDATE SET "
                    "period_key=excluded.period_key, used_in_period=excluded.used_in_period, "
                    "draws_total=draws_total + 1, wins=excluded.wins, bonus_used=excluded.bonus_used",
                    (aid, user_id, pkey, used, wins + (1 if tier else 0), bonus_used))
                self.db.execute("UPDATE counters SET total_draws = total_draws + 1, unique_users = unique_users + ? "
                                "WHERE activity_id=?", (1 if new_user else 0, aid))
                remaining = (base_left + bonus_left) - 1
                look = self._pick_look(aid, user_id, dept)
                cur = self.db.execute(
                    "INSERT INTO draws (activity_id, user_id, request_id, prize_id, reason, remaining, look_item, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (aid, user_id, request_id, tier["prize_id"] if tier else None, reason, remaining, look, now.isoformat()))
                seq = cur.lastrowid
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
            return 200, self._result(conf, tier["prize_id"] if tier else None, remaining, look, seq, reason, request_id)

    def _pick(self, conf):
        """按配置概率抽档位；落在剩余区间为未中奖。"""
        r = self.rng.random()
        acc = 0.0
        for t in conf["tiers"]:
            acc += t["probability"]
            if r < acc:
                return t
        return None

    def _pick_look(self, aid, user_id, dept=None):
        """每次参与掉下同一部位的两件候选单品（品味线，不是奖品）：先补齐上装、鞋、配饰，之后轮换。"""
        n = 0
        have = set()
        for (item,) in self.db.execute("SELECT look_item FROM draws WHERE activity_id=? AND user_id=? "
                                       "AND look_item IS NOT NULL", (aid, user_id)):
            have.add(item.split(":", 1)[0])
            n += 1
        missing = [s for s in style.SLOTS if s not in have]
        slot = missing[0] if missing else style.SLOTS[n % len(style.SLOTS)]
        pool = self.looks[slot]
        if slot == "top" and dept in style.DEPT_CATEGORY:
            pool = [i for i in pool if style.items()[i]["category"] == style.DEPT_CATEGORY[dept]] or pool
        a, b = self.rng.sample(pool, 2)
        return "%s:%s|%s" % (slot, a, b)

    def _result(self, conf, prize_id, remaining, look, seq, reason, request_id, replayed=False):
        out = {"prize_id": prize_id, "remaining_chances": remaining, "draw_seq": seq,
               "outcome": "win" if prize_id else "no_prize"}
        if look:
            slot, cands = look.split(":", 1)
            out["slot"], out["candidates"] = slot, cands.split("|")
        if request_id is not None:
            out["request_id"] = request_id
        if replayed:
            out["replayed"] = True
        return out

    # ------------------------------------------------------------------ 查询与附加次数
    def stats(self):
        with self._lock:
            conf = self._live
            if conf is None:
                return {"tiers": [], "total_draws": 0, "unique_users": 0}
            aid = conf["activity_id"]
            tiers = [{"prize_id": r[0], "stock_total": r[1], "issued": r[2]} for r in self.db.execute(
                "SELECT prize_id, stock_total, issued FROM tiers WHERE activity_id=? ORDER BY idx", (aid,))]
            c = self.db.execute("SELECT total_draws, unique_users FROM counters WHERE activity_id=?", (aid,)).fetchone() or (0, 0)
            return {"activity_id": aid, "tiers": tiers, "total_draws": c[0], "unique_users": c[1]}

    def me(self, user_id):
        with self._lock:
            conf = self._live
            if conf is None:
                return None
            aid = conf["activity_id"]
            r = self.db.execute("SELECT period_key, used_in_period, draws_total, wins, bonus_granted, bonus_used, share_claimed "
                                "FROM users WHERE activity_id=? AND user_id=?", (aid, user_id)).fetchone()
            keys = ("period_key", "used_in_period", "draws_total", "wins", "bonus_granted", "bonus_used", "share_claimed")
            u = dict(zip(keys, r)) if r else None
            pkey = self._period_key(conf, datetime.now(timezone.utc))
            base_left, bonus_left = self._remaining(conf, u, pkey)
            hist = [{"draw_seq": h[0], "prize_id": h[1], "look_item": h[2], "picked": h[4], "at": h[3]} for h in self.db.execute(
                "SELECT seq, prize_id, look_item, created_at, picked FROM draws WHERE activity_id=? AND user_id=? ORDER BY seq",
                (aid, user_id))]
            look = self._look(hist)
            row = self.db.execute("SELECT share_code, stylist_json FROM looks WHERE activity_id=? AND user_id=?",
                                  (aid, user_id)).fetchone()
            return {"user_id": user_id, "remaining_chances": base_left + bonus_left, "base_left": base_left,
                    "bonus_left": bonus_left, "draws_total": u["draws_total"] if u else 0, "wins": u["wins"] if u else 0,
                    "share_claimed": bool(u and u["share_claimed"]), "history": hist, "look": look,
                    "share_code": row[0] if row else None,
                    "votes": self._vote_counts(aid, row[0]) if row else {"A": 0, "B": 0}}

    # ------------------------------------------------------------------ 品味线：挑选、分享码、投票、排行榜（与发奖无关）
    @staticmethod
    def _look(hist):
        A, B = {}, {}
        pending = None
        last = hist[-1]["draw_seq"] if hist else None
        for h in hist:
            if not h.get("look_item"):
                continue
            slot, cands = h["look_item"].split(":", 1)
            cands = cands.split("|")
            if h.get("picked"):
                A[slot] = h["picked"]
                B[slot] = next((c for c in cands if c != h["picked"]), None)
            elif h["draw_seq"] == last:
                pending = {"draw_seq": h["draw_seq"], "slot": slot, "candidates": cands}
            else:
                A[slot], B[slot] = cands[0], cands[1]
        a = [A.get(s) for s in style.SLOTS]
        b = [B.get(s) for s in style.SLOTS]
        return {"A": a, "B": b, "pending": pending, "score": style.score(a)}

    def pick(self, user_id, draw_seq, item_id):
        with self._lock:
            conf = self._live
            if conf is None:
                return 403, {"error": "no_activity"}
            aid = conf["activity_id"]
            r = self.db.execute("SELECT look_item, picked FROM draws WHERE activity_id=? AND user_id=? AND seq=?",
                                (aid, user_id, draw_seq)).fetchone()
            if not r or not r[0]:
                return 404, {"error": "draw_not_found", "message": "找不到这次参与"}
            cands = r[0].split(":", 1)[1].split("|")
            if item_id not in cands:
                return 400, {"error": "bad_pick", "message": "只能从这次掉落的两件里选"}
            if r[1] and r[1] != item_id:
                return 409, {"error": "already_picked", "message": "这次已经选过了", "picked": r[1]}
            self.db.execute("BEGIN IMMEDIATE")
            try:
                self.db.execute("UPDATE draws SET picked=? WHERE activity_id=? AND user_id=? AND seq=?",
                                (item_id, aid, user_id, draw_seq))
                hist = [{"draw_seq": h[0], "look_item": h[1], "picked": h[2]} for h in self.db.execute(
                    "SELECT seq, look_item, picked FROM draws WHERE activity_id=? AND user_id=? ORDER BY seq", (aid, user_id))]
                look = self._look(hist)
                sc = look["score"]["total"] if look["score"] else None
                key = "|".join(x or "" for x in look["A"])
                ex = self.db.execute("SELECT share_code FROM looks WHERE activity_id=? AND user_id=?", (aid, user_id)).fetchone()
                if ex:
                    self.db.execute("UPDATE looks SET score=?, look_key=?, updated_at=? WHERE activity_id=? AND user_id=?",
                                    (sc, key, _now(), aid, user_id))
                else:
                    self.db.execute("INSERT INTO looks (activity_id, user_id, share_code, score, look_key, updated_at) "
                                    "VALUES (?, ?, ?, ?, ?, ?)", (aid, user_id, secrets.token_urlsafe(6), sc, key, _now()))
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
            return 200, {"look": look}

    def _vote_counts(self, aid, code):
        out = {"A": 0, "B": 0}
        for c, n in self.db.execute("SELECT choice, COUNT(*) FROM votes WHERE activity_id=? AND share_code=? GROUP BY choice",
                                    (aid, code)):
            out[c] = n
        return out

    def look_by_code(self, code):
        with self._lock:
            conf = self._live
            if conf is None:
                return None
            aid = conf["activity_id"]
            r = self.db.execute("SELECT user_id FROM looks WHERE activity_id=? AND share_code=?", (aid, code)).fetchone()
            if not r:
                return None
            hist = [{"draw_seq": h[0], "look_item": h[1], "picked": h[2]} for h in self.db.execute(
                "SELECT seq, look_item, picked FROM draws WHERE activity_id=? AND user_id=? ORDER BY seq", (aid, r[0]))]
            look = self._look(hist)
            return {"share_code": code, "owner": mask(r[0]), "A": look["A"], "B": look["B"],
                    "score_A": look["score"], "score_B": style.score(look["B"]), "votes": self._vote_counts(aid, code)}

    def vote(self, code, voter_id, choice):
        if choice not in ("A", "B"):
            return 400, {"error": "bad_request", "message": "choice 只能是 A 或 B"}
        with self._lock:
            conf = self._live
            if conf is None:
                return 403, {"error": "no_activity"}
            aid = conf["activity_id"]
            r = self.db.execute("SELECT user_id FROM looks WHERE activity_id=? AND share_code=?", (aid, code)).fetchone()
            if not r:
                return 404, {"error": "not_found"}
            if r[0] == voter_id:
                return 400, {"error": "self_vote", "message": "不能给自己投票"}
            self.db.execute("INSERT OR IGNORE INTO votes (activity_id, share_code, voter_id, choice, created_at) VALUES (?, ?, ?, ?, ?)",
                            (aid, code, voter_id, choice, _now()))
            mine = self.db.execute("SELECT choice FROM votes WHERE activity_id=? AND share_code=? AND voter_id=?",
                                   (aid, code, voter_id)).fetchone()[0]
            return 200, {"votes": self._vote_counts(aid, code), "your_vote": mine}

    def leaderboard(self, limit=10, board="all"):
        """board="all"：总榜；board="today"：今日主题榜（今天完成或更新、且至少 THEME_MIN_HITS 件切题的搭配）。"""
        with self._lock:
            conf = self._live
            if conf is None:
                return []
            if board != "today":
                rows = self.db.execute("SELECT user_id, score, look_key FROM looks WHERE activity_id=? AND score IS NOT NULL "
                                       "ORDER BY score DESC, updated_at ASC LIMIT ?", (conf["activity_id"], limit)).fetchall()
                return [{"player": mask(u), "score": s, "look": k.split("|")} for u, s, k in rows]
            th = style.daily_theme(conf["start"], conf["timezone"])
            rows = self.db.execute("SELECT user_id, score, look_key FROM looks WHERE activity_id=? AND score IS NOT NULL "
                                   "AND updated_at >= ? AND updated_at < ? ORDER BY score DESC, updated_at ASC",
                                   (conf["activity_id"], th["day_start_utc"], th["day_end_utc"])).fetchall()
            out = []
            for u, s, k in rows:
                ids = k.split("|")
                hits = style.theme_hits(ids, th["key"])
                if hits >= style.THEME_MIN_HITS:
                    out.append({"player": mask(u), "score": s, "look": ids, "theme_hits": hits})
                if len(out) >= limit:
                    break
            return out

    def stylist_cache(self, user_id, key, value=None):
        """AI 造型师点评按搭配缓存：同一套搭配只生成一次。"""
        with self._lock:
            conf = self._live
            if conf is None:
                return None
            aid = conf["activity_id"]
            r = self.db.execute("SELECT stylist_json FROM looks WHERE activity_id=? AND user_id=?", (aid, user_id)).fetchone()
            if value is None:
                if r and r[0]:
                    got = json.loads(r[0])
                    return got if got.get("key") == key else None
                return None
            self.db.execute("UPDATE looks SET stylist_json=? WHERE activity_id=? AND user_id=?",
                            (json.dumps(dict(value, key=key), ensure_ascii=False), aid, user_id))
            return value

    def claim_share_bonus(self, user_id):
        with self._lock:
            conf = self._live
            if conf is None:
                return 403, {"error": "no_activity"}
            n = conf.get("share_bonus_draws") or 0
            if n <= 0:
                return 400, {"error": "no_share_bonus", "message": "本活动没有分享奖励"}
            now = datetime.now(timezone.utc)
            if not (conf["start"] <= now <= conf["end"]):
                return 403, {"error": "activity_not_open"}
            aid = conf["activity_id"]
            self.db.execute("BEGIN IMMEDIATE")
            try:
                r = self.db.execute("SELECT share_claimed FROM users WHERE activity_id=? AND user_id=?", (aid, user_id)).fetchone()
                if r and r[0]:
                    self.db.execute("ROLLBACK")
                    return 200, {"granted": 0, "message": "分享奖励已领取过"}
                self.db.execute(
                    "INSERT INTO users (activity_id, user_id, period_key, bonus_granted, share_claimed) VALUES (?, ?, ?, ?, 1) "
                    "ON CONFLICT (activity_id, user_id) DO UPDATE SET bonus_granted = bonus_granted + ?, share_claimed = 1",
                    (aid, user_id, self._period_key(conf, now), n, n))
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
            return 200, {"granted": n}

    def tier_issued(self):
        s = self.stats()
        return {t["prize_id"]: t for t in s["tiers"]}


def mask(uid):
    """排行榜和投票页只显示打码后的玩家名。"""
    return (uid[:3] + "•••" + uid[-2:]) if len(uid) > 6 else uid[:1] + "•••"


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()
