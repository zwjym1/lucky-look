"""Capture O4 screenshots from a disposable local service and a real browser."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.parse import urlencode
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from playwright.sync_api import Error, expect, sync_playwright


SRC = Path(__file__).resolve().parents[1]
SUBMISSION = SRC.parent
BASE = "http://127.0.0.1:8090"
LANGUAGES = ("en", "zh")
MOBILE = {"width": 375, "height": 812}
DESKTOP = {"width": 1280, "height": 900}
CX_FILES = ("CX-E01", "CX-E02", "CX-E04", "CX-E05", "CX-E06", "CX-E07_not_started",
            "CX-E07_ended", "CX-E08", "CX-E11", "CX-E12")
OPS_FILES = ("OPS-01_preview", "OPS-02", "OPS-03", "OPS-04",
             "OPS-05_user", "OPS-06_versions", "OPS-07", "OPS-08")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def api(path, body=None, expected=200):
    request = Request(BASE + path)
    if body is not None:
        request = Request(BASE + path, json.dumps(body).encode("utf-8"),
                          {"Content-Type": "application/json"})
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as error:
        response = error
    with response:
        result = json.load(response)
        assert response.code == expected, f"{path}: HTTP {response.code}, expected {expected}: {result}"
        return result


@contextmanager
def service(scratch):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 8090))
    excluded = {"O4_LLM_API_KEY", "DEEPSEEK_API_KEY", "O4_OPS_TOKEN", "O4_RESET_TOKEN"}
    env = {name: os.environ[name] for name in os.environ if name.upper() not in excluded}
    env["PYTHONIOENCODING"] = "utf-8"
    log_path = scratch / "server.log"
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            [sys.executable, "-B", "server.py", "--port", "8090",
             "--db", str(scratch / "evidence.sqlite3"), "--fresh"],
            cwd=SRC, env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            deadline = monotonic() + 10
            while process.poll() is None and monotonic() < deadline:
                try:
                    if api("/api/activity")["activity_id"]:
                        break
                except URLError:
                    sleep(0.1)
            else:
                raise RuntimeError(f"本地服务启动失败：{log_path.read_text(encoding='utf-8')}")
            yield
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def launch(chromium):
    try:
        return chromium.launch()
    except Error as error:
        if "Executable doesn't exist" not in str(error):
            raise
        return chromium.launch(channel="msedge")


def import_config(config, note, *, publish=False, modification=False):
    draft = api("/ops/api/import", {"config": config, "as_modification": modification, "note": note})
    if publish:
        assert not draft["check"]["errors"], draft["check"]["errors"]
        api("/ops/api/publish", {"draft_id": draft["draft_id"]})
    return draft


def window(mode):
    api("/ops/api/window", {"mode": mode})
    assert api("/api/activity")["status"] == mode


def check_in_view(locator):
    expect(locator).to_be_in_viewport(ratio=0.95)


class Evidence:
    def __init__(self, directory):
        self.directory = directory
        self.items = []

    def save(self, stem, page, state, checks, *, ui="zh", target=None, full_page=False):
        if not stem.startswith("OPS-") and ui == "zh":
            stem += "_zh"
        path = self.directory / f"{stem}.png"
        if target is None:
            page.screenshot(path=path, full_page=full_page)
        else:
            target.screenshot(path=path)
        self.items.append({
            "file": path.name, "item": stem.split("_", 1)[0], "ui": ui,
            "viewport": "1280x900" if stem.startswith("OPS-") else "375x812@2",
            "state": state, "checks": checks,
        })

    def finish(self, activity_id):
        expected = {name + suffix + ".png" for name in CX_FILES for suffix in ("", "_zh")}
        expected.update(name + ".png" for name in OPS_FILES)
        assert {item["file"] for item in self.items} == expected
        assert len(self.items) == len(expected)
        manifest = {"generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "server": BASE, "restored_activity_id": activity_id, "items": self.items}
        content = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        (self.directory / "manifest.json").write_bytes(content.encode("utf-8"))


def open_play(page, ui, user):
    page.goto(BASE + "/play?" + urlencode({"ui": ui, "uid": user}), wait_until="domcontentloaded")
    expect(page.locator("html")).to_have_attribute("lang", ui)
    expect(page.locator("#pid")).to_contain_text(user)
    page.wait_for_function("document.querySelector('#mq').naturalWidth > 0")


def draw(page):
    with page.expect_response(lambda res: res.url == BASE + "/api/draw") as pending:
        page.locator("#cta").click()
    assert pending.value.ok, f"开抽失败 HTTP {pending.value.status}"
    return pending.value.json()


def pick(page, result):
    choices = page.locator("#sheet.on [data-pick]")
    expect(choices).to_have_count(2)
    chosen = choices.first.get_attribute("data-pick")
    assert chosen in result["candidates"]
    with page.expect_response(lambda res: res.url == BASE + "/api/pick") as pending:
        choices.first.click()
    assert pending.value.ok, f"选择单品失败 HTTP {pending.value.status}"
    expect(page.locator("#sheet.on")).to_have_count(0)
    expect(page.locator("#cta")).not_to_have_attribute("data-reopen", "1")
    return chosen


def me(user):
    return api("/api/me?" + urlencode({"user_id": user}))


def prize_name(tier, ui):
    if ui in tier["i18n"]:
        return tier["i18n"][ui]["name"]
    reward = tier["reward"]
    if reward["type"] == "coupon":
        return f"{reward['value']} {reward['currency']} 优惠券"
    if reward["type"] == "points":
        return f"{reward['value']} 积分"
    assert reward["type"] == "free_shipping", reward
    return "免邮券"


def capture_home(page, output):
    activity = api("/api/activity")
    top_tier = activity["tiers"][0]
    for ui in LANGUAGES:
        user = f"ev_new_{ui}"
        open_play(page, ui, user)
        expect(page.locator("#title")).to_have_text("Lucky Look")
        headings = ("Draw", "Pick", "Win") if ui == "en" else ("开抽", "挑选", "赢奖")
        for index, label in enumerate(headings, 1):
            content = page.locator(f"#s{index}h")
            expect(content).to_have_text(label)
            check_in_view(content)
        expect(page.locator("#s3")).to_contain_text(prize_name(top_tier, ui))
        expect(page.locator("#cta")).to_be_enabled()
        for selector in ("#title", "#s3", "#cta"):
            check_in_view(page.locator(selector))
        assert me(user)["draws_total"] == 0
        output.save("CX-E01", page, "新用户首屏", {"draws_total": 0, "steps": list(headings),
                    "top_prize": prize_name(top_tier, ui), "draw_enabled": True}, ui=ui)

        rows = page.locator("#oddRows tr")
        expect(rows).to_have_count(len(activity["tiers"]) + 1)
        for index, tier in enumerate(activity["tiers"]):
            cells = rows.nth(index).locator("td")
            expect(cells.nth(0)).to_have_text(prize_name(tier, ui))
            percent = float(cells.nth(1).inner_text().strip().rstrip("%"))
            assert abs(percent - tier["probability"] * 100) < 0.01
            expect(cells.nth(2)).to_have_text(f"{tier['remaining']:,} / {tier['stock_total']:,}")
        page.locator("#oddsH").scroll_into_view_if_needed()
        check_in_view(page.locator("#oddRows"))
        output.save("CX-E02", page, "规则公示各档名称、概率和剩余名额",
                    {"tiers": len(activity["tiers"]), "matched_live_odds_and_stock": True}, ui=ui)


def scenario(demo, name, probabilities):
    config = deepcopy(demo)
    config["activity_id"] = f"evidence_{name}"
    config["tiers"] = config["tiers"][:len(probabilities)]
    for tier, probability in zip(config["tiers"], probabilities):
        tier["probability"] = probability
    window_from = api("/api/activity")["time_window"]
    config["time_window"] = window_from
    return config


def capture_win_and_miss(page, output, demo):
    win = scenario(demo, "win", [1.0])
    import_config(win, "中奖反馈取证", publish=True)
    tier = win["tiers"][0]
    for ui in LANGUAGES:
        open_play(page, ui, f"ev_win_{ui}")
        result = draw(page)
        assert result["prize_id"] == tier["prize_id"]
        message = page.locator("#msg .banner.win")
        expect(message).to_contain_text(prize_name(tier, ui))
        expect(message).to_contain_text(tier["usage"][ui])
        message.scroll_into_view_if_needed()
        check_in_view(message)
        expect(page.locator("#sheet.on")).to_have_count(0)
        output.save("CX-E04", page, "必中活动真实中奖，展示奖品和使用说明",
                    {"prize_id": result["prize_id"], "prize_name": prize_name(tier, ui),
                     "usage": tier["usage"][ui]}, ui=ui)
    import_config(demo, "恢复原演示活动", publish=True)
    assert api("/ops/api/state")["live"] == demo
    if api("/api/activity")["status"] != "open":
        window("open")

    import_config(scenario(demo, "miss", [0.0]), "未中奖承接取证", publish=True)
    for ui in LANGUAGES:
        open_play(page, ui, f"ev_miss_{ui}")
        result = draw(page)
        assert result["outcome"] == "no_prize"
        miss_text = "No prize tag this time" if ui == "en" else "这次未中奖"
        expect(page.locator("#rvFront")).to_contain_text(miss_text)   # 先在舞台上翻出"空吊牌"
        expect(page.locator("#sheet.on [data-pick]")).to_have_count(2)
        expect(page.locator("#pickRes")).to_contain_text(miss_text)   # 挑选面板顶部保留本次结果
        check_in_view(page.locator("#pickRes"))
        check_in_view(page.locator("#pickH"))
        output.save("CX-E05", page, "未中奖并进入二选一挑单品", {"outcome": result["outcome"],
                    "choices": len(result["candidates"])}, ui=ui)
    import_config(demo, "恢复演示活动以验证活动状态", publish=True)
    if api("/api/activity")["status"] != "open":
        window("open")


def capture_limits_and_window(page, output):
    count = api("/api/activity")["limits"]["per_user_draws"]
    for ui in LANGUAGES:
        user = f"ev_limit_{ui}"
        open_play(page, ui, user)
        for _ in range(count):
            pick(page, draw(page))
        status = me(user)
        assert status["remaining_chances"] == 0 and status["draws_total"] == count
        expect(page.locator("#cta")).to_be_disabled()
        message = page.locator("#msg .banner.warn")
        expect(message).to_contain_text("You've used all your tries" if ui == "en" else "你的机会已经用完了")
        expect(message.locator("[data-share]")).to_be_visible()
        message.scroll_into_view_if_needed()
        check_in_view(message)
        output.save("CX-E06", page, "次数用完并显示分享加次入口", {"remaining_chances": 0,
                    "draws_total": count, "share_bonus_visible": True}, ui=ui)

    for mode, labels in (("not_started", ("The fitting room isn't open yet", "试衣间还没开门")),
                         ("ended", ("This event has ended", "活动已经结束"))):
        window(mode)
        for ui, label in zip(LANGUAGES, labels):
            open_play(page, ui, f"ev_{mode}_{ui}")
            expect(page.locator("#cta")).to_be_disabled()
            message = page.locator("#msg")
            expect(message).to_contain_text(label)
            message.scroll_into_view_if_needed()
            check_in_view(message)
            check_in_view(page.locator("#cta"))
            output.save("CX-E07_" + mode, page, label,
                        {"activity_status": mode, "draw_disabled": True}, ui=ui)
    window("open")


def capture_sold_out_and_mobile(page, output, demo):
    config = scenario(demo, "sold", [1.0, 0.0])
    config["tiers"][0]["stock_total"] = 1
    import_config(config, "售罄取证", publish=True)
    assert api("/ops/api/simulate", {"users": 1, "draws": 1, "prefix": "ev_sell"})["ok_draws"] == 1
    for current, original in zip(config["tiers"], demo["tiers"]):
        current["probability"] = original["probability"]
    import_config(config, "恢复正常概率，保留已发放记录", publish=True, modification=True)
    activity = api("/api/activity")
    first, second = activity["tiers"]
    assert first["remaining"] == 0 and second["remaining"] > 0 and second["probability"] > 0
    for ui in LANGUAGES:
        open_play(page, ui, f"ev_sold_{ui}")
        rows = page.locator("#oddRows tr")
        expect(rows.nth(0)).to_contain_text("Sold out" if ui == "en" else "已抢光")
        expect(rows.nth(1)).to_contain_text(f"{second['remaining']:,} / {second['stock_total']:,}")
        page.locator("#oddsH").scroll_into_view_if_needed()
        check_in_view(page.locator("#oddRows"))
        output.save("CX-E08", page, "第一档售罄，其余档仍有库存",
                    {"sold_out_prize": first["prize_id"], "remaining_other_tier": second["remaining"]}, ui=ui)

    import_config(demo, "恢复演示活动以验证移动端", publish=True)
    if api("/api/activity")["status"] != "open":
        window("open")
    for ui in LANGUAGES:
        user = f"ev_mobile_{ui}"
        open_play(page, ui, user)
        chosen = pick(page, draw(page))
        assert chosen == me(user)["look"]["A"][0]
        # Reload the genuine saved look. The visually closed sheet has fixed
        # positioning and a full-page capture can otherwise include its old contents.
        open_play(page, ui, user)
        expect(page.locator("#sheet [data-pick]")).to_have_count(0)
        chosen_slot = page.locator("#slots img").first
        expect(chosen_slot).to_be_visible()
        page.wait_for_function("document.querySelector('#slots img').naturalWidth > 0")
        page.wait_for_function("""id => {
            const top = document.querySelector('#pTop');
            const form = document.querySelector('#mq');
            return (form.src.includes('__' + id + '.webp') && form.complete && form.naturalWidth > 0) ||
                   (top.src.endsWith('/' + id + '.webp') && top.complete && top.naturalWidth > 0 &&
                    getComputedStyle(top).visibility === 'visible' && !top.hidden);
        }""", arg=chosen)
        width = page.evaluate("document.documentElement.scrollWidth")
        assert width <= 375, f"CX-E11 {ui}: 页面宽 {width}px，超出 375px"
        # Chromium can paint fixed, offscreen elements when capturing beyond
        # the viewport. Keep the tested width and extend only the capture height.
        height = page.evaluate("document.documentElement.scrollHeight")
        page.set_viewport_size({"width": MOBILE["width"], "height": height})
        try:
            assert page.evaluate("document.documentElement.scrollWidth") == width
            check_in_view(page.locator("#pid"))
            page.wait_for_function("""() =>
                document.querySelector('#sheet').getBoundingClientRect().top >= window.innerHeight
            """)
            output.save("CX-E11", page, "375px 宽完成一次抽取和挑选", {"scroll_width": width,
                        "picked_item": chosen, "draws_total": 1, "pick_sheet_closed": True,
                        "full_page_capture_height": height}, ui=ui, full_page=True)
        finally:
            page.set_viewport_size(MOBILE)


def capture_ai_copy(page, output):
    config = read_json(SUBMISSION / "eval_outputs" / "G01.json")["config"]
    import_config(config, "导入正式评测 G01 文案", publish=True)
    if api("/api/activity")["status"] != "open":
        window("open")
    assert api("/api/activity")["copy"] == config["copy"]
    for ui in LANGUAGES:
        open_play(page, ui, f"ev_ai_{ui}")
        result = draw(page)
        if result["outcome"] == "win":
            # G01 allows one win per guest; after that every draw is a real miss.
            pick(page, result)
            result = draw(page)
        assert result["outcome"] == "no_prize"
        if ui == "en":
            expect(page.locator("#title")).to_have_text(config["copy"]["en"]["title"])
            expect(page.locator("#sub")).to_have_text(config["copy"]["en"]["subtitle"])
        else:
            # 中文界面没有中文活动文案时，标题沿用活动的英文标题（页面规则：标题是活动名，不按界面语言改写）
            expect(page.locator("#title")).to_have_text(config["copy"].get("en", {}).get("title") or "Lucky Look")
            expect(page.locator("#sub")).to_contain_text("抽吊牌")
        miss_text = "No prize tag this time" if ui == "en" else "这次未中奖"
        expect(page.locator("#rvFront")).to_contain_text(miss_text)
        expect(page.locator("#sheet.on [data-pick]")).to_have_count(2)
        expect(page.locator("#pickRes")).to_contain_text(miss_text)
        visible_copy = " ".join(page.locator(item).inner_text() for item in ("#title", "#sub", "#pickRes", "#pickS"))
        assert not re.search(r"必中|保证得到|guaranteed?\s+(?:to win|prize|reward)", visible_copy, re.I)
        check_in_view(page.locator("#sub"))
        check_in_view(page.locator("#pickRes"))
        output.save("CX-E12", page, "正式 G01 活动的实际未中奖反馈",
                    {"source": "eval_outputs/G01.json", "outcome": result["outcome"],
                     "g01_generated_copy_rendered": ui == "en",
                     "checked_visible_copy": visible_copy}, ui=ui)


def load_draft(page, config, note, *, modification=False, tab="generate"):
    # The console has no import button. Send its draft request to the real import
    # endpoint and let the unchanged console render the real server response.
    requested = BASE + ("/ops/api/generate" if tab == "generate" else "/ops/api/modify")
    target = BASE + "/ops/api/import"

    def use_import(route):
        route.continue_(url=target, post_data={"config": config, "note": note,
                                             "as_modification": modification})

    page.route(requested, use_import)
    try:
        page.locator(f"#tabs [data-k='{tab}']").click()
        page.locator("#text").fill(note)
        with page.expect_response(lambda res: res.request.method == "POST" and
                                  res.url in (requested, target)) as pending:
            page.locator("#go").click()
        assert pending.value.ok, pending.value.text()
        draft = pending.value.json()
        expect(page.locator("#dMeta")).to_contain_text(draft["draft_id"])
        expect(page.locator("#draftCard")).to_be_visible()
        return draft
    finally:
        page.unroute(requested, use_import)


def capture_ops(page, output, demo):
    import_config(demo, "恢复演示活动以验证运营台", publish=True)
    if api("/api/activity")["status"] != "open":
        window("open")
    page.goto(BASE + "/ops", wait_until="domcontentloaded")

    invalid = deepcopy(demo)
    invalid["tiers"][0]["probability"] = 1.0
    draft = load_draft(page, invalid, "导入中奖率总和超过 100% 的配置")
    issues = draft["check"]["errors"]
    reason = next(issue["message"] for issue in issues if "probability" in issue["message"])
    banner = page.locator("#dBanners .banner.bad")
    expect(banner).to_contain_text("校验未通过")
    expect(banner).to_contain_text(reason)
    expect(page.locator("#publish")).to_be_disabled()
    failed_preview = page.frame_locator("#pv").locator("#msg .banner.bad")
    expect(failed_preview).to_be_visible()
    failed_preview.scroll_into_view_if_needed()
    output.save("OPS-02", page, "概率总和越界，红色错误提示与禁用的发布按钮",
                {"error": reason, "publish_disabled": True}, target=page.locator("#draftCard"))

    g02 = read_json(SUBMISSION / "eval_outputs" / "G02.json")["config"]
    draft = load_draft(page, g02, "导入 G02 正式评测配置")
    assert not draft["check"]["errors"]
    expect(page.locator("#asmRows tr")).to_have_count(len(g02["assumptions"]))
    for item in g02["assumptions"]:
        expect(page.locator("#asmRows")).to_contain_text(item["path"])
    expect(page.locator("#kv .tagA").first).to_be_visible()
    output.save("OPS-03", page, "G02 系统补全标记、参数与补全原因",
                {"assumptions": [item["path"] for item in g02["assumptions"]]},
                target=page.locator("#kv").locator("xpath=.."))

    preview = page.frame_locator("#pv")
    expect(preview.locator("#previewBar")).to_contain_text("草稿预览")
    expect(preview.locator("#cta")).to_be_disabled()
    expect(preview.locator("#mq")).to_have_attribute("src", re.compile(r"\.webp$"))
    expect(preview.locator("#mq")).to_have_js_property("complete", True)
    expect(page.locator("#publish")).to_be_enabled()
    output.save("OPS-01_preview", page, "发布前的消费者手机预览，参与按钮禁用",
                {"preview_only": True, "preview_draw_disabled": True, "publish_enabled": True},
                target=page.locator("#pv").locator("xpath=.."))

    live = api("/ops/api/state")["live"]
    # Establish a real prior win so the before/after user query is demonstrable.
    cfg = scenario(live, "ops_history", [1.0])
    import_config(cfg, "进行中修改前的演示活动", publish=True)
    assert api("/api/draw", {"user_id": "ev_ops_user"})["prize_id"] == cfg["tiers"][0]["prize_id"]
    before = me("ev_ops_user")
    changed = deepcopy(cfg)
    changed["limits"]["per_user_draws"] += 2
    changed["tiers"][0]["stock_total"] += 30
    draft = load_draft(page, changed, "导入进行中修改：次数与库存", modification=True)
    paths = {change["path"] for change in draft["changes"]}
    assert paths == {"limits.per_user_draws", "tiers[0].stock_total"}, paths
    diff = page.locator("#diffBox")
    for path in sorted(paths):
        expect(diff).to_contain_text(path)
    expect(diff.locator(".del")).to_have_count(2)
    expect(diff.locator(".add")).to_have_count(2)
    output.save("OPS-04", page, "活动基础次数和头奖库存修改前后对照",
                {"changed_fields": sorted(paths)}, target=diff)

    page.locator("#uid").fill("ev_ops_user")
    page.locator("#uq").click()
    user_box = page.locator("#uOut")
    expect(user_box).to_contain_text(f"剩余 {before['remaining_chances']} 次")
    with page.expect_response(lambda res: res.url == BASE + "/ops/api/publish") as pending:
        page.locator("#publish").click()
    published = pending.value.json()
    assert pending.value.ok and published["mode"] == "updated_in_place", published
    after = me("ev_ops_user")
    assert before["history"] == after["history"] and before["wins"] == after["wins"] == 1
    assert before["draws_total"] == after["draws_total"] == 1
    assert after["remaining_chances"] == before["remaining_chances"] + 2
    page.locator("#uq").click()
    expect(user_box).to_contain_text(f"剩余 {after['remaining_chances']} 次")
    expect(user_box).to_contain_text("已参与 1 次")
    expect(user_box).to_contain_text(cfg["tiers"][0]["prize_id"])
    output.save("OPS-05_user", page, "发布进行中修改后，同一用户已用次数与中奖记录保留",
                {"user": "ev_ops_user", "draws_before": before["draws_total"],
                 "draws_after": after["draws_total"], "remaining_before": before["remaining_chances"],
                 "remaining_after": after["remaining_chances"], "history_preserved": True},
                target=user_box.locator("xpath=.."))

    versions = page.locator("#vers")
    expect(versions.locator("li.live")).to_contain_text(f"v{published['version']}")
    expect(versions.get_by_role("button", name="回滚").first).to_be_visible()
    expect(page.locator("#toast")).to_be_hidden()
    output.save("OPS-06_versions", page, "生效版本和旧版本旁的回滚按钮",
                {"live_version": published["version"], "rollback_visible": True},
                target=versions.locator("xpath=.."))

    m03 = read_json(SUBMISSION / "eval_outputs" / "M03.json")["config"]
    draft = load_draft(page, m03, "导入 M03 跨站点复用结果", tab="reuse")
    assert not draft["check"]["errors"]
    summary = page.locator("#sum")
    expect(summary).to_contain_text("沙特")
    expect(summary).to_contain_text(m03["time_window"]["timezone"])
    expect(summary).to_contain_text("、".join(m03["locales"]))
    expect(summary).to_contain_text(m03["tiers"][0]["reward"]["currency"])
    output.save("OPS-07", page, "M03 沙特站复用结果，显示币种、时区与语言",
                {"source": "eval_outputs/M03.json", "region": m03["region"],
                 "currency": m03["tiers"][0]["reward"]["currency"],
                 "timezone": m03["time_window"]["timezone"], "locales": m03["locales"]},
                target=summary)
    assert summary.inner_text() == draft["summary"]["zh"]
    restored = load_draft(page, live, "导入演示活动检查规则摘要")
    assert summary.inner_text() == restored["summary"]["zh"]
    output.save("OPS-08", page, "与所导入配置一致的中文规则摘要",
                {"matches_server_summary": True}, target=summary)


def collect(output, demo):
    with sync_playwright() as playwright:
        browser = launch(playwright.chromium)
        try:
            mobile = browser.new_page(viewport=MOBILE, device_scale_factor=2, is_mobile=True,
                                      has_touch=True, reduced_motion="reduce", locale="en-US")
            desktop = browser.new_page(viewport=DESKTOP, locale="zh-CN")
            if api("/api/activity")["status"] != "open":
                window("open")
            capture_home(mobile, output)
            capture_win_and_miss(mobile, output, demo)
            capture_limits_and_window(mobile, output)
            capture_sold_out_and_mobile(mobile, output, demo)
            capture_ai_copy(mobile, output)
            capture_ops(desktop, output, demo)
        finally:
            browser.close()


def main():
    demo = read_json(SRC / "data" / "demo_activity.json")
    runtime = SRC / "runtime"
    runtime.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="evidence-", dir=runtime) as temporary:
        scratch = Path(temporary)
        output = Evidence(scratch)
        with service(scratch):
            try:
                collect(output, demo)
            finally:
                import_config(demo, "取证结束，恢复原演示配置", publish=True)
                assert api("/ops/api/state")["live"] == demo
                assert api("/api/activity")["activity_id"] == demo["activity_id"]
        output.finish(demo["activity_id"])
        destination = SUBMISSION / "screenshots"
        destination.mkdir(exist_ok=True)
        for item in output.items:
            (scratch / item["file"]).replace(destination / item["file"])
        (scratch / "manifest.json").replace(SUBMISSION / "screenshots_manifest.json")  # screenshots/ 里只能放图片
    print(f"已采集 {len(output.items)} 张截图及清单，已恢复演示活动并关闭本地服务。")


if __name__ == "__main__":
    main()
