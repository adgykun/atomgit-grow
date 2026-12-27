#!/usr/bin/env python3
"""AtomCode CodingPlan 精确状态感知与到期续领辅助。

2026-12-27 实测接口（无需 Playwright，秒级精度）：
    GET https://web-api.atomgit.com/widget/api/v1/token_usage/codingplan_token_usage

返回要点：
    codingplan_free: {status, claimed_at, expires_at, remaining_days, total_days, plan_name}
    current_usage:   {window_hours: 5, reset_at, seconds_until_reset, usage_percent, ...}
    rate_limit_windows: [{call_limit: 300, calls_used: 2, window_size_seconds: 18000, ...}]

平台规则与调度含义：
* Lite-体验版 7 天有效期，claimed_at/expires_at 精确到秒。
  有效期内重复 `atomcode login` 不会延长；过期后第一次 login 会自动领取新 7 天，
  刷新 claimed_at/expires_at。因此「严丝合缝」的目标是把到期后的**第一次 login**
  尽量压到 expires_at 附近，空窗只取决于 GitHub Actions 何时能调度到。
* 5 小时滚动窗口是限流窗口（300 次/5h），本仓库每 2 小时最多 1 次对话、
  实测用量 0%，不构成约束，不需要去卡窗口刷新点。
"""

from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional

import requests

import atomgit_grow as grow

USAGE_URL = "https://web-api.atomgit.com/widget/api/v1/token_usage/codingplan_token_usage"
BJ = timezone(timedelta(hours=8))
# 距到期多少秒内值得在当次 runner 里守候，避免长时间占住 Actions 分钟数
DEFAULT_WAIT_WINDOW_S = 900
# 守候轮询间隔
POLL_INTERVAL_S = 15
# 领取后允许服务端落盘/刷新的等待时间
SETTLE_S = 15


def parse_bj(value: Optional[str]) -> Optional[datetime]:
    """把 API 里的 '2026-12-26T15:20:58' 解析成北京时间 aware datetime。"""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=BJ)
        return dt.astimezone(BJ)
    except ValueError:
        return None


def fetch_usage(cookie: str, *, session: Optional[requests.Session] = None) -> dict[str, Any]:
    """读取 CodingPlan 状态；失败返回 {'error': ...}，不抛异常。"""
    own = session is None
    sess = session or requests.Session()
    try:
        payload, _ = grow._request(
            sess, "GET", USAGE_URL,
            headers=grow._headers(cookie, "https://web-api.atomgit.com"),
        )
        free = payload.get("codingplan_free") or {}
        usage = payload.get("current_usage") or {}
        windows = payload.get("rate_limit_windows") or []
        win = windows[0] if windows else {}
        claimed = parse_bj(free.get("claimed_at"))
        expires = parse_bj(free.get("expires_at"))
        return {
            "plan": free.get("plan_name"),
            "status": free.get("status"),
            "claimed_at": free.get("claimed_at"),
            "expires_at": free.get("expires_at"),
            "remaining_days": free.get("remaining_days"),
            "total_days": free.get("total_days"),
            "claimed_ts": claimed.timestamp() if claimed else None,
            "expires_ts": expires.timestamp() if expires else None,
            "window_hours": usage.get("window_hours") or win.get("window_hours"),
            "reset_at": usage.get("reset_at"),
            "usage_percent": usage.get("usage_percent"),
            "call_limit": win.get("call_limit"),
            "calls_used": win.get("calls_used"),
        }
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:200]}
    finally:
        if own:
            sess.close()


def assess(usage: Mapping[str, Any], *, now_ts: Optional[float] = None) -> dict[str, Any]:
    """根据 expires_at 判断当前是否需要续领、距到期多久。"""
    now = now_ts if now_ts is not None else time.time()
    expires = usage.get("expires_ts")
    status = usage.get("status")
    if expires is None:
        return {"expired": False, "seconds_to_expiry": None, "needs_renew": False,
                "status": status, "reason": "no_expires_at"}
    delta = float(expires) - now
    expired = delta <= 0
    return {
        "expired": expired,
        "seconds_to_expiry": round(delta, 1),
        "needs_renew": expired or status not in (1, "1", True),
        "status": status,
        "reason": "expired" if expired else "active",
    }


def wait_for_expiry(
    usage: Mapping[str, Any],
    *,
    max_wait_s: int = DEFAULT_WAIT_WINDOW_S,
    now_ts: Optional[float] = None,
    sleeper=time.sleep,
) -> bool:
    """距到期 <= max_wait_s 时在 runner 内守候到 expires_at + 5s，返回是否触发了等待。

    这样当 GitHub 恰好把某一档调度到到期前不久时，续领时刻能紧贴 expires_at，
    而不是提前 1 小时空领（有效期内重复领取不延长）或等下一档 cron。
    """
    now = now_ts if now_ts is not None else time.time()
    expires = usage.get("expires_ts")
    if expires is None:
        return False
    delta = float(expires) - now
    if delta <= 0 or delta > max_wait_s:
        return False
    sleeper(min(delta + 5, max_wait_s + 5))
    return True


def wait_for_settled_claim(
    cookie: str,
    old_claimed_at: Optional[str],
    *,
    timeout_s: int = SETTLE_S,
    now_ts: Optional[float] = None,
    sleeper=time.sleep,
    fetcher=fetch_usage,
) -> dict[str, Any]:
    """login 后轮询接口，确认 claimed_at 已刷新（续领成功）。"""
    deadline = (now_ts if now_ts is not None else time.time()) + timeout_s
    latest: dict[str, Any] = {}
    while True:
        latest = fetcher(cookie)
        if latest.get("claimed_at") and latest.get("claimed_at") != old_claimed_at:
            return {"renewed": True, "claimed_at": latest["claimed_at"],
                    "expires_at": latest.get("expires_at"), "usage": latest}
        if (now_ts if now_ts is not None else time.time()) >= deadline:
            break
        sleeper(POLL_INTERVAL_S)
    return {"renewed": False, "claimed_at": latest.get("claimed_at"),
            "expires_at": latest.get("expires_at"), "usage": latest}
