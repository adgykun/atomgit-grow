#!/usr/bin/env python3
"""CodingPlan 轻量到期守卫（纯 API，不需 Playwright/CLI）。

每 10 分钟查一次秒级 expires_at 与 5 小时窗口额度：
* 距到期 <= 10 分钟：在 runner 内守候到 expires_at + 5s，再用 workflow_dispatch
  立刻触发主 workflow（dispatch 不受 GitHub schedule 随机延迟影响），让续领紧贴到期点；
* 已过期：立刻用 workflow_dispatch 触发主 workflow 补跑（同一轮过期 30 分钟内不重复触发）；
* 过期超过 90 分钟仍未续上：按北京时间自然日推一条飞书，避免静默断档。
* 状态文件只在关键字段变化时写盘/提交（避免每 10 分钟一个空 commit）；
  同一轮里顺带调用 report_credits.py --atomgit-quota 刷新看板额度（带去重）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional

import atomgit_grow as grow
import codingplan
from daily_tasks import normalize_cookie

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".codingplan-watch.json")
BJ = timezone(timedelta(hours=8))
WAIT_WINDOW_S = 600
DISPATCH_INTERVAL_S = 1800
ALERT_AFTER_S = 5400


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


def dispatch_main() -> bool:
    """用 workflow_dispatch 立即触发主 workflow，绕过 schedule 延迟。"""
    try:
        subprocess.run(
            ["gh", "workflow", "run", "atomgit-grow.yml", "--ref", "main"],
            check=True, capture_output=True, text=True, timeout=60,
        )
        return True
    except Exception as exc:  # noqa: BLE001
        print("[watch] dispatch failed: %s" % str(exc)[:200], file=sys.stderr)
        return False


def send_feishu(text: str, webhook: str) -> bool:
    import requests
    try:
        payload = {"msg_type": "text", "content": {"text": text}}
        resp = requests.post(webhook, json=payload, timeout=20)
        return '"code":0' in resp.text
    except Exception as exc:  # noqa: BLE001
        print("[watch] feishu failed: %s" % str(exc)[:200], file=sys.stderr)
        return False


def main() -> int:
    cookie = normalize_cookie(grow.load_cookie())
    usage = codingplan.fetch_usage(cookie)
    state = load_state()
    prev_core = {k: v for k, v in state.items() if k != "checked_at"}
    report: dict[str, Any] = {"task": "codingplan-watch", "codingplan": usage}
    if usage.get("error"):
        report.update({"action": "api_error", "ok": False})
        grow.emit(report)
        return 1

    now = time.time()
    claimed = usage.get("claimed_at")
    expires = usage.get("expires_at")
    delta = float(usage["expires_ts"]) - now if usage.get("expires_ts") else None
    assess = codingplan.assess(usage, now_ts=now)
    report["assessment"] = assess

    # 新领取成功：清掉旧告警记录
    if claimed and state.get("claimed_at") and claimed != state["claimed_at"]:
        state.pop("alert_date", None)
        state["last_renewed_at"] = claimed

    action = "healthy"
    if delta is not None and 0 < delta <= WAIT_WINDOW_S:
        # 恰好落在到期前 10 分钟内：守候到过期点再触发续领
        codingplan.wait_for_expiry(usage, max_wait_s=WAIT_WINDOW_S, now_ts=now)
        now = time.time()
        if dispatch_main():
            action = "dispatched_at_expiry"
            state["last_dispatch_ts"] = now
            state["last_dispatch_for"] = claimed
    elif assess["expired"]:
        elapsed = -delta
        last_ts = float(state.get("last_dispatch_ts") or 0)
        if state.get("last_dispatch_for") == claimed and now - last_ts < DISPATCH_INTERVAL_S:
            action = "dispatch_throttled"
        elif dispatch_main():
            action = "dispatched_overdue"
            state["last_dispatch_ts"] = now
            state["last_dispatch_for"] = claimed
        if elapsed >= ALERT_AFTER_S:
            day = datetime.now(BJ).strftime("%Y-%m-%d")
            if state.get("alert_date") != day:
                webhook = os.environ.get("FEISHU_WEBHOOK", "").strip()
                if webhook:
                    text = (
                        "AtomGit CodingPlan 到期未续领\n"
                        "到期时间：%s\n已超时：%.1f 小时\n已重新触发签到任务，请留意。"
                        % (expires, elapsed / 3600)
                    )
                    if send_feishu(text, webhook):
                        state["alert_date"] = day
                        action += "+alert"
    state["claimed_at"] = claimed
    state["expires_at"] = expires
    state["checked_at"] = datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S")
    core = {k: v for k, v in state.items() if k != "checked_at"}
    if core != prev_core or not os.path.exists(STATE_FILE):
        save_state(state)
    report.update({"action": action, "ok": True, "state": state})
    grow.emit(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
