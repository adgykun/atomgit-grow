#!/usr/bin/env python3
"""AtomGit CANN 课程学习（cann-study-part）自动打卡。

机制（2026-12-24 实测）：
    任务卡 → cann/cann-learning-hub README 每节的「在线体验」→
    https://ai.atomgit.com/user/{user}/notebookcann?...&path=<目录>&scanFilePath=<目录>/<文件>.ipynb
    → 落到 atomgit.com/user/{user}/notebookcann/lab?cannNotebookId=...
    → 页内 iframe 是 CANNLab 的 JupyterLab（aihub-run.atomgit.com/learning/...）
    平台按 scanFilePath 指向的 .ipynb 执行状态扫描结算：全部 cell 跑完才算 1 节，
    重复打开已完成文件 / 只打开未运行 不奖励，每日上限 8 次，1 小时内结算。

本脚本：每天挑一节（按日期轮换，可用 CANN_SECTION 指定），打开 lab，
命令面板执行 Run All Cells，轮询到执行结束再关闭页面。

环境变量：
    ATOMGIT_COOKIE / ATOMGIT_COOKIE_FILE  登录态（沿用主脚本）
    ATOMGIT_USERNAME                      默认取 cookie 里的 GitCodeUserName
    CANN_SECTION                          指定小节，形如 quick_start/cann_basics/01_ai_basics.ipynb
    CANN_MAX_MINUTES                      单节最长等待分钟数，默认 40
    CANN_DAILY_LIMIT                      每日最多自动跑几节，默认 1；达到就跳过
    CANN_DRY_RUN=1                        只打印将要跑的小节，不启动浏览器

状态文件 `.cann-state.json`（仓库根目录，由 workflow 提交回写）记录当天跑了哪几节，
用来实现「已完成直接跳过，额度用完就空跑」。
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional
from urllib.parse import quote

import requests

import atomgit_grow as grow
from daily_tasks import normalize_cookie

REPO = "cann/cann-learning-hub"
ROOTS = ("quick_start", "reference_practice", "standard_course", "tutorials", "skills")
LAB_URL = ("https://ai.atomgit.com/user/{user}/notebookcann"
           "?repoUrl=https://atomgit.com/{repo}.git&ttl=120&diskSize=40Gi"
           "&path={dir}&scanFilePath={path}")

TZ = timezone(timedelta(hours=8))
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cann-state.json")


def _headers(cookie: str) -> dict[str, str]:
    headers = dict(grow._headers(cookie, ""))
    headers.update({"X-Platform": "web", "X-App-Version": "0", "X-App-Channel": "gitcode-fe",
                    "X-Device-Type": "pc", "X-Device-ID": "unknown",
                    "X-Network-Type": "4g", "X-OS-Version": "Windows 10"})
    return headers


def _username(cookie: str) -> str:
    match = re.search(r"GitCodeUserName=([^;]+)", cookie)
    return (match.group(1) if match else "") or ""


def discover_sections(cookie: str, base_url: str) -> list[str]:
    project = quote(REPO, safe="")
    found: list[str] = []

    def tree(path: str) -> list[dict[str, Any]]:
        try:
            resp = requests.get(
                "%s/api/v2/projects/%s/repository/tree" % (base_url, project),
                headers=_headers(cookie), params={"ref": "master", "path": path, "per_page": 100},
                timeout=25,
            )
            if resp.status_code != 200:
                return []
            return (resp.json() or {}).get("content") or []
        except Exception:  # noqa: BLE001
            return []

    def walk(path: str, depth: int) -> None:
        if depth > 2:
            return
        for item in tree(path):
            if item.get("type") == "tree":
                walk(item["path"], depth + 1)
            elif str(item.get("name", "")).endswith(".ipynb"):
                found.append(item["path"])

    for root in ROOTS:
        walk(root, 1)
    return sorted(found)


def pick_section(sections: list[str], *, forced: Optional[str] = None) -> str:
    if not sections:
        raise RuntimeError("no .ipynb section discovered")
    if forced:
        if forced not in sections:
            raise RuntimeError("section not in repo: %s" % forced)
        return forced
    day = datetime.now(TZ).timetuple().tm_yday
    return sections[day % len(sections)]


def load_state() -> dict[str, Any]:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return {}


def save_state(state: Mapping[str, Any]) -> None:
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=1, sort_keys=True)
    except Exception:  # noqa: BLE001
        pass


def run_section(cookie: str, username: str, section: str, *, max_minutes: int = 40) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    directory = section.rsplit("/", 1)[0]
    url = LAB_URL.format(user=username, repo=REPO, dir=directory, path=section)
    deadline = time.time() + max_minutes * 60
    result: dict[str, Any] = {"section": section, "url": url}

    cookies = []
    for chunk in cookie.split(";"):
        chunk = chunk.strip()
        if chunk and "=" in chunk:
            name, value = chunk.split("=", 1)
            cookies.append({"name": name, "value": value, "domain": ".atomgit.com", "path": "/"})

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--no-sandbox"])
        context = browser.new_context(user_agent=grow.USER_AGENT, locale="en-US")
        context.add_cookies(cookies)
        page = context.new_page()
        page.set_default_timeout(60000)

        page.goto(url, wait_until="domcontentloaded")
        # 等 JupyterLab 的 iframe 就绪
        frame = None
        deadline = time.time() + max_minutes * 60
        while time.time() < deadline:
            page.wait_for_timeout(3000)
            frame = next((f for f in page.frames if "aihub-run" in f.url), None)
            if frame:
                try:
                    if "JupyterLab" in (frame.title() or ""):
                        break
                except Exception:  # noqa: BLE001
                    pass
        if not frame:
            result["error"] = "lab iframe not loaded"
            result["frames"] = [(f.url or "")[:80] for f in page.frames]
            context.close()
            browser.close()
            return result

        page.wait_for_timeout(3000)
        try:
            frame.click("body", timeout=15000)  # 先让焦点进入 JupyterLab iframe
        except Exception:  # noqa: BLE001
            pass
        page.keyboard.press("Control+Shift+C")
        page.wait_for_timeout(1500)
        page.keyboard.type("Run All Cells", delay=25)
        page.wait_for_timeout(1200)
        clicked = frame.evaluate(
            """() => {
                const item = [...document.querySelectorAll('.lm-CommandPalette-item')]
                    .find(el => /^(Run All Cells|运行全部单元格|运行所有单元格)$/.test((el.innerText || '').trim()));
                if (!item) return 'no-item';
                item.click();
                return 'clicked';
            }"""
        )
        result["trigger"] = clicked
        if clicked != "clicked":
            context.close()
            browser.close()
            result["error"] = "Run All Cells command not found"
            return result

        stable = 0
        outputs = 0
        while time.time() < deadline:
            page.wait_for_timeout(5000)
            try:
                state = frame.evaluate(
                    """() => ({
                        outputs: document.querySelectorAll('.jp-OutputArea-output').length,
                        busy: !!document.querySelector('.jp-mod-busy'),
                        running: document.querySelectorAll('.jp-InputPrompt[data-jp-kernel-user]').length,
                        cells: document.querySelectorAll('.jp-Notebook-cell').length
                    })"""
                )
            except Exception:  # noqa: BLE001
                state = {}
            if state:
                result.update({k: v for k, v in state.items() if k != "busy"})
                if not state.get("busy") and int(state.get("outputs") or 0) > 0:
                    stable += 1
                    outputs = int(state.get("outputs") or 0)
                    if stable >= 3:
                        result["finished"] = True
                        break
                else:
                    stable = 0
        result.setdefault("finished", False)
        result["outputs"] = outputs or result.get("outputs", 0)
        context.close()
        browser.close()
    return result


def run(*, env: Optional[Mapping[str, str]] = None) -> int:
    values = env if env is not None else os.environ
    try:
        cookie = normalize_cookie(grow.load_cookie(values))
        base_url = grow.resolve_base_url(values)
    except grow.ConfigError as exc:
        grow.emit({"provider": grow.PROVIDER, "task": "cann-study", "result": "CONFIG_ERROR",
                   "ok": False, "message": str(exc)})
        return 2

    username = str(values.get("ATOMGIT_USERNAME") or "").strip() or _username(cookie)
    if not username:
        grow.emit({"provider": grow.PROVIDER, "task": "cann-study", "result": "CONFIG_ERROR",
                   "ok": False, "message": "username not found in cookie; set ATOMGIT_USERNAME"})
        return 2

    try:
        sections = discover_sections(cookie, base_url)
        section = pick_section(sections, forced=str(values.get("CANN_SECTION") or "").strip() or None)
    except Exception as exc:  # noqa: BLE001
        grow.emit({"provider": grow.PROVIDER, "task": "cann-study", "result": "DISCOVERY_ERROR",
                   "ok": False, "message": str(exc)})
        return 1

    today = datetime.now(TZ).strftime("%Y-%m-%d")
    limit = int(str(values.get("CANN_DAILY_LIMIT") or "1").strip() or 1)
    state = load_state()
    if state.get("date") != today:
        state = {"date": today, "count": 0, "sections": []}
    if int(state.get("count") or 0) >= limit:
        grow.emit({"provider": grow.PROVIDER, "task": "cann-study", "result": "SKIP_DONE",
                   "ok": True, "message": "today's quota reached (%s/%s)" % (state.get("count"), limit),
                   "sections": len(sections), "state": state})
        return 0
    if section in (state.get("sections") or []):
        grow.emit({"provider": grow.PROVIDER, "task": "cann-study", "result": "SKIP_DONE",
                   "ok": True, "message": "section already done today", "section": section})
        return 0

    report: dict[str, Any] = {"provider": grow.PROVIDER, "task": "cann-study",
                              "sections": len(sections), "picked": section}
    if str(values.get("CANN_DRY_RUN") or "").strip() == "1":
        report.update({"result": "DRY_RUN", "ok": True})
        grow.emit(report)
        return 0

    max_minutes = int(str(values.get("CANN_MAX_MINUTES") or "40").strip() or 40)
    started = time.time()
    try:
        result = run_section(cookie, username, section, max_minutes=max_minutes)
    except Exception as exc:  # noqa: BLE001
        report.update({"result": "BROWSER_ERROR", "ok": False, "message": str(exc)[:200]})
        grow.emit(report)
        return 1

    if result.get("finished"):
        state.setdefault("sections", []).append(section)
        state["count"] = int(state.get("count") or 0) + 1
        save_state(state)
        report["state"] = state

    report["section_result"] = result
    report["elapsed_seconds"] = int(time.time() - started)
    report["result"] = "OK" if result.get("finished") else "UNFINISHED"
    report["ok"] = bool(result.get("finished"))
    grow.emit(report)
    return 0 if result.get("finished") else 1


def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    argparse.ArgumentParser(description="AtomGit CANN 课程小节自动执行（Run All Cells）").parse_args(argv)
    return run()


if __name__ == "__main__":
    sys.exit(main())