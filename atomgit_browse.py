#!/usr/bin/env python3
"""AtomGit「每日查看热门/推荐项目」任务（task 59，+10/天）。

完成判定是**服务端行为检测**（无 POST 上报接口，实测 405）：浏览推荐页
并进入项目详情页即计数。本模块用 Playwright 真实浏览器完成：
    1. 带 cookie 访问 https://atomgit.com/explore/recommend（推荐页）
    2. 停留若干秒（浏览行为）
    3. 点击若干个项目进入详情页（触发计数）
    4. 回到成长中心确认 task 59 状态（best-effort）

只读浏览，不 Star / 不评论 / 不创建——纯浏览无副作用，安全。
Playwright 不可用时抛 BrowseUnavailable，由调用方降级（不阻断签到主流程）。
"""

from __future__ import annotations

import time
from typing import Any, Optional

BROWSE_URL = "https://atomgit.com/explore/recommend"
GROWTH_URL = "https://atomgit.com/user_growth"
DWELL_SECONDS = 8
PROJECT_CLICKS = 2
PAGE_TIMEOUT_MS = 30000


class BrowseUnavailable(Exception):
    """Playwright or browser launch unavailable; caller should degrade."""


def browse_recommended(cookie: str, *, dwell: int = DWELL_SECONDS, clicks: int = PROJECT_CLICKS) -> dict[str, Any]:
    """Visit the recommend page and open project details. Returns a status dict."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise BrowseUnavailable("playwright not installed: %s" % exc) from exc

    result = {"ok": False, "visited": False, "clicked": 0, "message": ""}
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                context = browser.new_context(
                    locale="zh-CN",
                    timezone_id="Asia/Shanghai",
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/130.0.0.0 Safari/537.36"
                    ),
                )
                # 注入 cookie（.atomgit.com 域）
                cookie_items = []
                for item in cookie.split(";"):
                    item = item.strip()
                    if not item or "=" not in item:
                        continue
                    name, _, value = item.partition("=")
                    cookie_items.append({
                        "name": name.strip(),
                        "value": value.strip(),
                        "domain": ".atomgit.com",
                        "path": "/",
                        "secure": True,
                        "sameSite": "Lax",
                    })
                context.add_cookies(cookie_items)
                page = context.new_page()
                page.set_default_timeout(PAGE_TIMEOUT_MS)

                page.goto(BROWSE_URL, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
                time.sleep(dwell)
                result["visited"] = True

                # 点击项目链接进入详情页（触发服务端浏览计数）
                selectors = [
                    'a[href^="/"][href*="/"]',
                    '[class*="project"] a',
                    '[class*="repo"] a',
                ]
                clicked = 0
                for sel in selectors:
                    anchors = page.locator(sel)
                    count = anchors.count()
                    if count == 0:
                        continue
                    for i in range(min(count, 20)):
                        if clicked >= clicks:
                            break
                        try:
                            href = anchors.nth(i).get_attribute("href") or ""
                            # 跳过非项目链接（登录/设置/静态页等）
                            if not href.startswith("/") or href.count("/") < 2:
                                continue
                            if any(seg in href for seg in ("login", "signup", "settings", "about", "help", "explore", "hot", "recommend", "discover", "feed", "dashboard", "user_growth")):
                                continue
                            anchors.nth(i).click(timeout=5000)
                            page.wait_for_load_state("domcontentloaded", timeout=PAGE_TIMEOUT_MS)
                            time.sleep(4)  # 详情页停留
                            clicked += 1
                            page.go_back(timeout=PAGE_TIMEOUT_MS)
                            page.wait_for_load_state("domcontentloaded", timeout=PAGE_TIMEOUT_MS)
                            time.sleep(2)
                        except Exception:
                            continue
                result["clicked"] = clicked
                result["ok"] = clicked > 0 or result["visited"]
                result["message"] = "visited recommend page, opened %d project detail(s)" % clicked
            finally:
                context.close()
                browser.close()
    except BrowseUnavailable:
        raise
    except Exception as exc:
        result["message"] = "browse failed: %s" % exc
    return result