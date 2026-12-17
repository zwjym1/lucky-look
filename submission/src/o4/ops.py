# -*- coding: utf-8 -*-
"""运营台接口 /ops/api/*：AI 草稿 → 程序校验 → 预览 → 运营确认 → 生效；版本历史与回滚。

AI 产出的永远只是"草稿"（draft），只有 POST publish 才会写进发奖引擎。
草稿和版本持久化在 runtime/ops_state.json，服务重启后仍可回滚。
"""
import copy
import json
import os
import random
import string
import threading
import time
from datetime import datetime, timedelta, timezone

from . import configlib as C
from . import public
from .ai import llm, pipeline


def _now():
    return datetime.now(timezone.utc).astimezone().replace(microsecond=0).isoformat()


def _rid(n=8):
    return "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(n))


class Ops(object):
    def __init__(self, engine, runtime_dir):
        self.engine = engine
        self.path = os.path.join(runtime_dir, "ops_state.json")
        self.lock = threading.Lock()
        self.state = {"versions": [], "drafts": {}}
        if os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as f:
                    self.state = json.load(f)
            except (OSError, ValueError):
                pass
        self.set_fault = lambda mode, count: None

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    # ------------------------------------------------------------------ 生命周期
    def bootstrap(self, cfg):
        self.engine.publish(cfg)
        self._add_version(cfg, "启动时加载的演示活动", "bootstrap", None)

    def on_reset(self, cfg):
        pass  # /api/reset 是测试接口，不进入运营版本历史

    def _add_version(self, cfg, note, kind, draft_id, mode=None):
        with self.lock:
            v = {"version": len(self.state["versions"]) + 1, "activity_id": cfg["activity_id"], "config": cfg,
                 "published_at": _now(), "note": note, "kind": kind, "draft_id": draft_id, "mode": mode}
            self.state["versions"].append(v)
            self._save()
        return v

    def _put_draft(self, d):
        with self.lock:
            self.state["drafts"][d["draft_id"]] = d
            if len(self.state["drafts"]) > 200:
                for k in sorted(self.state["drafts"], key=lambda k: self.state["drafts"][k]["created_at"])[:50]:
                    self.state["drafts"].pop(k, None)
            self._save()
        return d

    # ------------------------------------------------------------------ 路由
    def handle(self, method, path, q, body):
        fn = getattr(self, "api_" + path.replace("/", "_"), None)
        if fn is None:
            return 404, {"error": "not_found"}
        return fn(method, q, body)

    def api_state(self, method, q, body):
        cfg = self.engine.live_config
        vers = self.state["versions"]
        return 200, {"ai_available": llm.configured(), "model": llm.model_name(),
                     "live": cfg, "live_version": vers[-1]["version"] if vers else None,
                     "stats": self.engine.stats(),
                     "summary": {"zh": C.rule_summary(cfg, "zh"), "en": C.rule_summary(cfg, "en")} if cfg and cfg.get("region") else None,
                     "versions": [{k: v[k] for k in ("version", "activity_id", "published_at", "note", "kind", "mode")} for v in vers[::-1]]}

    def _draft_from_result(self, kind, text, res, base_cfg):
        cfg = res.get("config")
        d = {"draft_id": "d_" + _rid(), "kind": kind, "created_at": _now(), "input_text": text,
             "status": res["status"], "config": cfg, "ai_config": copy.deepcopy(cfg), "base_config": base_cfg,
             "issues": res.get("issues", []), "questions": res.get("questions", []),
             "validation": res.get("validation"), "calls": res.get("calls", []), "manual_edits": []}
        if cfg:
            d["changes"] = res.get("changes") if res.get("changes") is not None else (pipeline.diff(base_cfg, cfg) if base_cfg else [])
            d["summary"] = {"zh": C.rule_summary(cfg, "zh"), "en": C.rule_summary(cfg, "en")}
            d["min_config"] = C.to_min(cfg)
            d["check"] = C.validate(cfg)
        return self._put_draft(d)

    def api_generate(self, method, q, body):
        text = (body.get("text") or "").strip()
        if not text:
            return 400, {"error": "bad_request", "message": "请输入一句话需求"}
        if not llm.configured():
            return 503, {"error": "ai_unavailable", "message": "未配置 DeepSeek 密钥（O4_LLM_API_KEY），一句话生成暂不可用；发奖服务不受影响"}
        res = pipeline.generate(text)
        return 200, self._draft_from_result("generate", text, res, None)

    def api_modify(self, method, q, body):
        text = (body.get("text") or "").strip()
        if not text:
            return 400, {"error": "bad_request", "message": "请输入一句话修改"}
        if not llm.configured():
            return 503, {"error": "ai_unavailable", "message": "未配置 DeepSeek 密钥（O4_LLM_API_KEY），一句话修改暂不可用"}
        base = self._base(body)
        if base is None:
            return 400, {"error": "no_base", "message": "没有可修改的配置"}
        res = pipeline.modify(text, base)
        kind = "reuse" if res.get("status") == "reused" else "modify"
        return 200, self._draft_from_result(kind, text, res, base)

    def _base(self, body):
        if body.get("base_draft") and body["base_draft"] in self.state["drafts"]:
            return copy.deepcopy(self.state["drafts"][body["base_draft"]]["config"])
        if body.get("base_version"):
            for v in self.state["versions"]:
                if v["version"] == int(body["base_version"]):
                    return copy.deepcopy(v["config"])
        return copy.deepcopy(self.engine.live_config) if self.engine.live_config else None

    def api_draft(self, method, q, body):
        did = (q.get("id") or [body.get("draft_id")])[0]
        d = self.state["drafts"].get(did)
        return (200, d) if d else (404, {"error": "not_found"})

    def api_edit(self, method, q, body):
        """运营在预览里手工改 JSON：重新校验，并记录人工改了哪些地方（manual_edits）。"""
        d = self.state["drafts"].get(body.get("draft_id"))
        if not d:
            return 404, {"error": "not_found"}
        cfg = body.get("config")
        if not isinstance(cfg, dict):
            return 400, {"error": "bad_request", "message": "config 必须是对象"}
        d["config"] = cfg
        d["manual_edits"] = [{"path": c["path"], "reason": body.get("reason") or "运营在预览中手工调整"}
                             for c in pipeline.diff(d.get("ai_config") or {}, cfg)]
        d["check"] = C.validate(cfg)
        try:
            d["summary"] = {"zh": C.rule_summary(cfg, "zh"), "en": C.rule_summary(cfg, "en")}
        except Exception:
            d["summary"] = None
        if d.get("base_config"):
            d["changes"] = pipeline.diff(d["base_config"], cfg)
        try:
            d["min_config"] = C.to_min(cfg)
        except Exception:
            d["min_config"] = None
        self._put_draft(d)
        return 200, d

    def api_validate(self, method, q, body):
        cfg = body.get("config")
        return 200, C.validate(cfg)

    def api_dryrun(self, method, q, body):
        from . import dryrun

        if method != "POST":
            return 405, {"error": "method_not_allowed"}
        cfg = body.get("config") if isinstance(body, dict) else None
        try:
            issues = C.validate(cfg)["errors"]
        except (AttributeError, OverflowError, TypeError, ValueError):
            issues = [{"path": "config", "message": "配置结构或数值不合法"}]
        if issues:
            return 400, {"error": "invalid_config", "issues": issues}
        params = {key: body[key] for key in ("participants", "draws_per_user", "daily_return", "seed") if key in body}
        return 200, dryrun.run(cfg, **params)

    def api_import(self, method, q, body):
        """导入一份已有配置（例如评测输出里的 config）成为草稿，同样要经过校验和确认。"""
        cfg = body.get("config")
        if not isinstance(cfg, dict):
            return 400, {"error": "bad_request", "message": "config 必须是对象"}
        base = copy.deepcopy(self.engine.live_config) if body.get("as_modification") else None
        d = self._draft_from_result("import", body.get("note") or "导入配置", {"status": "imported", "config": cfg}, base)
        return 200, d

    def api_publish(self, method, q, body):
        d = self.state["drafts"].get(body.get("draft_id"))
        if not d or not d.get("config"):
            return 404, {"error": "not_found", "message": "草稿不存在或没有可生效的配置"}
        chk = C.validate(d["config"])
        if chk["errors"]:
            return 400, {"error": "invalid_config", "message": "校验未通过，不能生效", "check": chk}
        try:
            mode = self.engine.publish(d["config"])
        except ValueError as e:
            return 400, {"error": "invalid_config", "message": str(e)}
        note = {"generate": "一句话生成", "modify": "一句话修改", "reuse": "一句话复用", "import": "导入配置"}.get(d["kind"], d["kind"])
        v = self._add_version(d["config"], "%s：%s" % (note, d["input_text"]), d["kind"], d["draft_id"], mode)
        d["published_version"] = v["version"]
        self._put_draft(d)
        return 200, {"ok": True, "version": v["version"], "mode": mode, "stats": self.engine.stats()}

    def api_versions(self, method, q, body):
        return 200, {"versions": [{k: v[k] for k in ("version", "activity_id", "published_at", "note", "kind", "mode")}
                                  for v in self.state["versions"][::-1]]}

    def api_version(self, method, q, body):
        n = int((q.get("v") or [body.get("version") or 0])[0])
        for v in self.state["versions"]:
            if v["version"] == n:
                return 200, v
        return 404, {"error": "not_found"}

    def api_rollback(self, method, q, body):
        n = int(body.get("version") or 0)
        target = next((v for v in self.state["versions"] if v["version"] == n), None)
        if not target:
            return 404, {"error": "not_found"}
        before = copy.deepcopy(self.engine.live_config)
        try:
            mode = self.engine.publish(target["config"])
        except ValueError as e:
            return 400, {"error": "rollback_rejected", "message": str(e)}
        v = self._add_version(target["config"], "回滚到 v%d" % n, "rollback", None, mode)
        return 200, {"ok": True, "version": v["version"], "mode": mode, "changes": pipeline.diff(before, target["config"]) if before else []}

    def api_user(self, method, q, body):
        uid = (q.get("user_id") or [body.get("user_id") or ""])[0]
        return 200, self.engine.me(uid) or {}

    def api_simulate(self, method, q, body):
        """运营自测：模拟 N 个用户各参与若干次（真实走发奖引擎），用于演示进行中修改与统计快照。"""
        users = max(1, min(2000, int(body.get("users") or 50)))
        per = max(1, min(20, int(body.get("draws") or 1)))
        prefix = body.get("prefix") or "sim%s" % datetime.now().strftime("%H%M%S")
        ok = 0
        for i in range(users):
            for _ in range(per):
                st, _ = self.engine.draw("%s_u%04d" % (prefix, i))
                ok += st == 200
        return 200, {"ok_draws": ok, "stats": self.engine.stats()}

    def api_fault(self, method, q, body):
        """演示异常：before = 下 N 次参与直接返回 503（未处理）；after = 已处理但响应丢失（客户端重试可取回结果）。"""
        mode = body.get("mode")
        if mode not in ("before", "after", None, "off"):
            return 400, {"error": "bad_request"}
        n = int(body.get("count") or 1)
        self.set_fault(None if mode in (None, "off") else mode, 0 if mode in (None, "off") else n)
        return 200, {"ok": True, "mode": mode, "count": n}

    def api_window(self, method, q, body):
        """演示用：把当前活动的时间窗口挪到"未开始 / 进行中 / 已结束"，仍走 publish（保留数据）。"""
        cfg = copy.deepcopy(self.engine.live_config)
        tz = cfg["time_window"].get("timezone") or "UTC"
        now = datetime.now(timezone.utc)
        z = C.zone(tz)
        mode = body.get("mode")
        if mode == "open":
            s, e = now - timedelta(hours=1), now + timedelta(days=3)
        elif mode == "not_started":
            s, e = now + timedelta(hours=2), now + timedelta(days=3)
        elif mode == "ended":
            s, e = now - timedelta(days=3), now - timedelta(minutes=1)
        else:
            return 400, {"error": "bad_request"}
        cfg["time_window"]["start"] = s.astimezone(z).replace(microsecond=0).isoformat()
        cfg["time_window"]["end"] = e.astimezone(z).replace(microsecond=0).isoformat()
        self.engine.publish(cfg)
        v = self._add_version(cfg, "演示：时间窗口调整为 %s" % mode, "window", None, "updated_in_place")
        return 200, {"ok": True, "version": v["version"]}

    def api_preview(self, method, q, body):
        """草稿预览：用消费者页渲染草稿（不生效、不能参与）。"""
        did = (q.get("id") or [body.get("draft_id")])[0]
        d = self.state["drafts"].get(did)
        if not d or not d.get("config"):
            return 404, {"error": "not_found"}
        try:
            return 200, public.build(d["config"], None, preview=True)
        except ValueError as e:
            return 400, {"error": "invalid_config", "message": str(e)}

    def api_export_min(self, method, q, body):
        cfg = self.engine.live_config
        return 200, C.to_min(cfg) if cfg and cfg.get("limits") else {}
