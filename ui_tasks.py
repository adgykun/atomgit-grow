#!/usr/bin/env python3
"""AtomGit 前端点击类每日任务：先走浏览器真实点击（B），失败自动降级埋点重放（A）。

覆盖三项：
    daily-invite-share      每日分享        B: 邀请页点「Copy invite link」  A: 重放 page_click
    daily-view-recommended  每日查看推荐    B: 推荐页点首个卡片标题         A: 重放 PC_PageClick
    CANN_COMMUNITY_VISIT    每日访问 CANN   B: 打开 /cann                  A: 无（仅浏览）

不在本脚本内：cann-study-part（每完成 1 个 Notebook 小节 +200），需要真跑代码，无法自动化。

凭据沿用 ATOMGIT_COOKIE / ATOMGIT_COOKIE_FILE；输出一行 JSON。
"""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any, Mapping, Optional

import requests

import atomgit_grow as grow
from daily_tasks import normalize_cookie

WEB_API = "https://web-api.atomgit.com"
INVITE_URL = "https://atomgit.com/setting/points?type=invite"
RECOMMEND_URL = "https://atomgit.com/?p=seo"
CANN_URL = "https://atomgit.com/cann"
ATOMCODE_URL = "https://atomcode.atomgit.com/?source_module=growth_center"
PROJECT_URL = "https://atomgit.com/adgykun/wzry-lab"  # WebIDE 任务用的自有项目

SHARE_BEACON = ("%s/api/v1/report?event_id=page_click" % WEB_API,
                {"button_name": "常规邀请_复制邀请链接_PC"})
# 中文界面（zh-CN）点击推荐卡片时发出的真实埋点；英文界面发的是
# /api/v2/report 且 module_name="推荐_Trending today"，服务端不结算任务 59。
VIEW_BEACON = ("%s/api/v1/report?event_id=PC_PageClick" % WEB_API,
               {"repo_id": 0, "module_name": "推荐_今日热门", "page": 1,
                "repo_index": 0, "Project_card_star": "card"})

SHARE_TEXTS = ("Copy invite link", "复制邀请链接", "复制链接")
SHARE_REGEX = "Copy invite link|复制邀请链接|复制链接"
RECOMMEND_REGEX = "今日热门|热门推荐|Popular recommendations|Trending today"


def _extra_headers(cookie: str) -> dict[str, str]:
    headers = dict(grow._headers(cookie, ""))
    headers.update({
        "Content-Type": "application/json",
        "Origin": "https://atomgit.com",
        "Referer": "https://atomgit.com/",
        "X-Platform": "web",
        "X-App-Version": "0",
        "X-App-Channel": "gitcode-fe",
        "X-Device-Type": "pc",
        "X-Device-ID": "unknown",
        "X-Network-Type": "4g",
        "X-OS-Version": "Windows 10",
    })
    return headers


# ---------- A：埋点重放 ----------

def replay(cookie: str, url: str, payload: Mapping[str, Any]) -> bool:
    resp = requests.post(url, headers=_extra_headers(cookie), json=dict(payload), timeout=20)
    return 200 <= resp.status_code < 300


def replay_share(cookie: str) -> bool:
    return replay(cookie, *SHARE_BEACON)


def replay_view(cookie: str, repo_id: Optional[int] = None) -> bool:
    url, payload = VIEW_BEACON
    body = dict(payload)
    if repo_id:
        body["repo_id"] = int(repo_id)
    if not body.get("repo_id"):
        hot = requests.get(WEB_API + "/api/v2/projects",
                           headers=_extra_headers(cookie),
                           params={"page": 1, "per_page": 1, "order_by": "star_count"},
                           timeout=20).json()
        items = (hot or {}).get("content") or []
        if items:
            body["repo_id"] = int(items[0]["id"])
    return bool(body.get("repo_id")) and replay(cookie, url, body)


# ---------- B：浏览器真实点击 ----------

def _cookie_pairs(cookie: str) -> list[dict[str, Any]]:
    pairs = []
    for chunk in cookie.split(";"):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        name, value = chunk.split("=", 1)
        pairs.append({"name": name, "value": value, "domain": ".atomgit.com", "path": "/"})
    return pairs


def _first_title_in(module_text: str) -> Optional[str]:
    """从推荐模块文本里取首个卡片标题：TOP 1 后面那一行。"""
    lines = [ln.strip() for ln in module_text.splitlines() if ln.strip()]
    for idx, line in enumerate(lines):
        if line.upper().startswith("TOP"):
            for nxt in lines[idx + 1:]:
                if nxt and not nxt.upper().startswith("TOP") and len(nxt) <= 60:
                    return nxt
    return None


def _module_text(page, regex: str) -> str:
    return page.evaluate(
        """(rx) => {
            const re = new RegExp(rx, 'i');
            const nodes = [...document.querySelectorAll('div,section')]
                .filter(el => re.test((el.innerText || '').slice(0, 200)));
            if (!nodes.length) return '';
            const node = nodes.sort((a, b) =>
                (b.innerText || '').length - (a.innerText || '').length)[0];
            node.scrollIntoView({block: 'center'});
            return node.innerText || '';
        }""",
        regex,
    )


def browser_tasks(cookie: str, timeout_ms: int = 30000) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    result: dict[str, Any] = {}
    beacons: list[tuple[str, str]] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--no-sandbox"])
        context = browser.new_context(
            user_agent=grow.USER_AGENT,
            # 任务 59 只认中文界面发出的 /api/v1/report + module_name="推荐_今日热门"
            locale="zh-CN",
            permissions=["clipboard-read", "clipboard-write"],
        )
        context.add_cookies(_cookie_pairs(cookie))
        page = context.new_page()
        page.set_default_timeout(timeout_ms)
        page.on("request", lambda req: beacons.append((req.url, req.post_data or ""))
                if "/report" in req.url.lower() else None)

        def clear_guide() -> None:
            page.evaluate(
                "() => { document.querySelectorAll('.spotlight-guide, [class*=spotlight]')"
                ".forEach(el => el.remove()); }"
            )

        # 1) 每日分享
        try:
            page.goto(INVITE_URL, wait_until="domcontentloaded")
            page.wait_for_timeout(4000)
            clear_guide()
            btn = page.get_by_text(re.compile(SHARE_REGEX)).first
            btn.scroll_into_view_if_needed()
            btn.click()
            result["share"] = True
        except Exception as exc:  # noqa: BLE001
            result["share_error"] = str(exc)[:180]

        # 2) 每日查看推荐（等「今日热门」模块渲染完再点，并校验埋点确实发出）
        try:
            page.goto(RECOMMEND_URL, wait_until="domcontentloaded")
            page.wait_for_timeout(2000)
            clear_guide()
            module_text = ""
            for _ in range(20):
                module_text = _module_text(page, RECOMMEND_REGEX) or ""
                if "TOP 1" in module_text.upper():
                    break
                page.wait_for_timeout(500)
            title = _first_title_in(module_text)
            if not title:
                raise RuntimeError("recommend module title not found")
            before = len(beacons)
            page.get_by_text(title, exact=True).first.click()
            page.wait_for_timeout(4000)
            clicks = [body for url, body in beacons[before:]
                      if "event_id=PC_PageClick" in url and "推荐_今日热门" in body]
            result["view"] = True
            result["view_beacon"] = bool(clicks)
        except Exception as exc:  # noqa: BLE001
            result["view_error"] = str(exc)[:180]

        # 3) CANN 社区访问
        try:
            page.goto(CANN_URL, wait_until="domcontentloaded")
            page.wait_for_timeout(4000)
            result["cann"] = True
        except Exception as exc:  # noqa: BLE001
            result["cann_error"] = str(exc)[:180]

        # 4) 每月：AtomCode 访问（month-use-atomcode，+20）
        try:
            page.goto(ATOMCODE_URL, wait_until="domcontentloaded")
            page.wait_for_timeout(6000)
            result["atomcode"] = True
        except Exception as exc:  # noqa: BLE001
            result["atomcode_error"] = str(exc)[:180]

        # 5) WebIDE 浏览（web-ide-browse，+5）：会拉起 IDE 会话，默认关闭
        if str(os.environ.get("ATOMGIT_WEBIDE") or "").strip() == "1":
            try:
                page.goto(PROJECT_URL, wait_until="domcontentloaded")
                page.wait_for_timeout(3000)
                clear_guide()
                page.get_by_text(re.compile(r"^IDE$|WebIDE", re.I)).first.click()
                page.wait_for_timeout(10000)
                result["webide"] = True
            except Exception as exc:  # noqa: BLE001
                result["webide_error"] = str(exc)[:180]

        context.close()
        browser.close()
    return result


# ---------- 编排：B 优先，A 兜底 ----------

def _pending_tasks(cookie: str) -> dict[str, int]:
    from daily_tasks import fetch_tasks
    session = requests.Session()
    try:
        tasks = fetch_tasks(session, cookie, grow.resolve_base_url(None))
    finally:
        session.close()
    return {name: int(task.get("status", 2)) for name, task in tasks.items()}


def claim_unclaimed(cookie: str) -> bool:
    """点击完成后立刻按前端「一键领取」领掉待领奖励，避免长期停在 status=0。"""
    from daily_tasks import claim_all, fetch_tasks
    session = requests.Session()
    try:
        base = grow.resolve_base_url(None)
        tasks = fetch_tasks(session, cookie, base)
        if not any(task.get("status") == 0 for task in tasks.values()):
            return False
        claim_all(session, cookie, base)
        return True
    finally:
        session.close()


def run(*, env: Optional[Mapping[str, str]] = None) -> int:
    try:
        cookie = normalize_cookie(grow.load_cookie(env))
    except grow.ConfigError as exc:
        grow.emit({"provider": grow.PROVIDER, "result": "CONFIG_ERROR", "ok": False, "message": str(exc)})
        return 2

    status = {}
    try:
        status = _pending_tasks(cookie)
    except Exception as exc:  # noqa: BLE001
        status = {}

    targets = {
        "daily-invite-share": "share",
        "daily-view-recommended": "view",
        "CANN_COMMUNITY_VISIT": "cann",
        "month-use-atomcode": "atomcode",
    }
    if str((os.environ.get("ATOMGIT_WEBIDE") or "")).strip() == "1":
        targets["web-ide-browse"] = "webide"
    todo = [key for task, key in targets.items() if status.get(task, 2) == 2]
    if str((env or {}).get("ATOMGIT_FORCE_UI", "") or "").strip() == "1":
        todo = list(targets.values())  # 手动重跑 / 自测用，忽略任务已完成状态

    report: dict[str, Any] = {"provider": grow.PROVIDER, "result": "OK", "ok": True,
                              "pending": todo, "method": {}, "actions": {}}
    if not todo:
        report["message"] = "no pending ui task"
        grow.emit(report)
        return 0

    browser_result: dict[str, Any] = {}
    try:
        browser_result = browser_tasks(cookie)
        report["browser"] = {k: v for k, v in browser_result.items() if not k.endswith("_error")}
        errors = {k: v for k, v in browser_result.items() if k.endswith("_error")}
        if errors:
            report["browser_errors"] = errors
    except Exception as exc:  # noqa: BLE001  (playwright 未安装 / 启动失败)
        report["browser_errors"] = {"launch": str(exc)[:200]}

    # 逐项判定，浏览器没成功就走埋点重放
    ok_share = bool(browser_result.get("share"))
    ok_atomcode = bool(browser_result.get("atomcode"))
    # 点击成功还不够：必须确认「推荐_今日热门」的 PC_PageClick 埋点真的发出
    ok_view = bool(browser_result.get("view")) and bool(browser_result.get("view_beacon"))
    ok_cann = bool(browser_result.get("cann"))

    if "share" in todo and not ok_share:
        try:
            ok_share = replay_share(cookie)
            report["method"]["share"] = "replay" if ok_share else "failed"
        except Exception as exc:  # noqa: BLE001
            report["actions"]["share_error"] = str(exc)[:160]
    if "share" in todo and ok_share:
        report["method"].setdefault("share", "browser")

    if "view" in todo and not ok_view:
        try:
            ok_view = replay_view(cookie)
            report["method"]["view"] = "replay" if ok_view else "failed"
        except Exception as exc:  # noqa: BLE001
            report["actions"]["view_error"] = str(exc)[:160]
    if "view" in todo and ok_view:
        report["method"].setdefault("view", "browser")

    if "atomcode" in todo:
        report["method"]["atomcode"] = "browser" if ok_atomcode else "failed"

    if "cann" in todo:
        if ok_cann:
            report["method"]["cann"] = "browser"
        else:
            report["method"]["cann"] = "unavailable"  # 只有真实浏览才能计数

    # 平台结算有数十秒延迟：等任务真正变成「待领取」再一键领取，避免跨档才领
    if "view" in todo and ok_view:
        from daily_tasks import wait_task_settled
        session = requests.Session()
        try:
            base = grow.resolve_base_url(None)
            if wait_task_settled(session, cookie, base, "daily-view-recommended", timeout_s=60) == 2:
                ok_view = replay_view(cookie)
                report["method"]["view"] = "replay" if ok_view else "failed"
                if ok_view:
                    wait_task_settled(session, cookie, base, "daily-view-recommended", timeout_s=60)
        finally:
            session.close()

    try:
        if claim_unclaimed(cookie):
            report["claimed_all"] = True
    except Exception as exc:  # noqa: BLE001
        report["claim_error"] = str(exc)[:160]

    grow.emit(report)
    return 0 if all(report["method"].get(k) in ("browser", "replay")
                    for k in todo if k not in ("cann", "atomcode", "webide")) else 1


def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    import os
    argparse.ArgumentParser(description="AtomGit 前端点击类每日任务（浏览器优先，埋点兜底）").parse_args(argv)
    return run(env=os.environ)


if __name__ == "__main__":
    sys.exit(main())