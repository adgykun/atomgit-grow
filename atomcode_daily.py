#!/usr/bin/env python3
"""AtomGit 月度任务 month-use-atomcode（AtomCode 下载登录 + 一次对话）自动化。

任务要求（官方指南）：安装 AtomCode CLI → login 完成登录 → 在 CLI 里任意一次对话交互
→ 积分自动下发（月度任务，每月 1 号 00:00 重置）。

实测链路（2026-12-24）：
    install.sh 支持 ATOMCODE_PREFIX，免 sudo 装到用户目录；
    `atomcode login` 打印 https://acs.atomgit.com/s/<id>，浏览器用 AtomGit 账号点 Authorize，
    CLI 随即显示 Logged in as <user>；
    对话用 headless 模式 `atomcode -p "…"`。

脚本行为：先查任务状态——本月已领/待领就跳过（待领顺带领掉）；否则装 CLI → 登录 → 对话一次。
环境变量：ATOMGIT_COOKIE(_FILE)、ATOMCODE_BIN（默认自动查找/安装）、ATOMCODE_PROMPT。
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional

import atomgit_grow as grow
import codingplan
from daily_tasks import claim_task, fetch_tasks, normalize_cookie

TASK_NAME = "month-use-atomcode"
# 对话发出后服务端结算的宽限时间：超过该小时数仍“未完成”视为结算卡住，告警人工介入。
OVERDUE_HOURS = 24
# chat 后回查结算的等待窗口
SETTLE_WAIT_SECONDS = 240
SETTLE_POLL_INTERVAL = 30
# 网页工作台会话使用的提示词与 UA
WEB_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")
WEB_PROMPT = "你好，请用一句话介绍一下你自己。"
DASHBOARD_URL = "https://atomgit.com/dashboard/atomcode"
CODINGPLAN_URL = "https://atomgit.com/?tn=atomcode-coding-plan"
REMAIN_RE = re.compile(r"Remaining\s*\n?\s*(\d+)\s*/\s*7\s*days")
INSTALL_URL = "https://raw.atomgit.com/atomgit_atomcode/atomcode/raw/main/scripts/install.sh"
# 固定到 v5.3.1：v5.3.0 在已登录状态下对话会报
# "builder error: relative URL without a base"，v5.3.1 修复了该问题。
# 官方仅为 latest release 发布 sha256 清单，钉定版本没有清单，
# 因此这里钉住已验证的 linux-x64 二进制 sha256，安装后自行校验完整性。
PINNED_VERSION = "v5.3.1"
PINNED_SHA256 = {"linux-x64": "11b48355ccbe2d40324b2c0e6a9187a478c9a871b83d380263359fd21e3b9615"}
DEFAULT_PROMPT = "reply with the single word: ok"
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".atomcode-state.json")
LOGIN_URL_RE = re.compile(r"https://acs\.atomgit\.com/s/[A-Za-z0-9]+")


def log(msg: str) -> None:
    print("[atomcode] " + msg, file=sys.stderr, flush=True)


def find_binary(explicit: Optional[str] = None) -> Optional[str]:
    if explicit and os.path.isfile(explicit):
        return explicit
    found = shutil.which("atomcode")
    if found:
        return found
    local = os.path.join(os.path.expanduser("~"), ".local", "bin", "atomcode")
    return local if os.path.isfile(local) else None


def binary_version(binary: Optional[str]) -> Optional[str]:
    if not binary:
        return None
    try:
        out = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=20).stdout
    except Exception:  # noqa: BLE001
        return None
    match = re.search(r"(\d+\.\d+\.\d+)", out or "")
    return match.group(1) if match else None


def platform_key() -> str:
    os_name = {"linux": "linux", "darwin": "darwin"}.get(platform.system().lower(), platform.system().lower())
    arch_name = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(
        platform.machine().lower(), platform.machine().lower())
    return "%s-%s" % (os_name, arch_name)


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def install_binary() -> str:
    prefix = os.path.join(os.path.expanduser("~"), ".local", "bin")
    os.makedirs(prefix, exist_ok=True)
    binary = os.path.join(prefix, "atomcode")
    expected = PINNED_VERSION.lstrip("v")
    expected_digest = PINNED_SHA256.get(platform_key())
    if binary_version(binary) == expected:
        if not expected_digest or sha256_file(binary) == expected_digest:
            log("CLI %s already installed at %s" % (expected, binary))
            return binary
        log("cached CLI sha256 mismatch, reinstalling")
    # 钉定版本无官方清单，install.sh 需要 ALLOW_UNVERIFIED=1 才会下载；
    # 下载完成后用 PINNED_SHA256 自行校验，不长期信任未校验二进制。
    env = dict(os.environ, ATOMCODE_PREFIX=prefix, ATOMCODE_VERSION=PINNED_VERSION,
               ATOMCODE_ALLOW_UNVERIFIED="1")
    log("installing CLI %s into %s" % (PINNED_VERSION, prefix))
    attempts = 3
    last_err = ""
    for attempt in range(1, attempts + 1):
        proc = subprocess.run(
            ["sh", "-c", "curl -fsSL %s | sh" % INSTALL_URL],
            env=env, timeout=300,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        if proc.returncode == 0 and binary_version(binary) == expected:
            actual_digest = sha256_file(binary)
            if expected_digest and actual_digest != expected_digest:
                raise RuntimeError("atomcode sha256 mismatch for %s: %s" % (platform_key(), actual_digest))
            return binary
        last_err = (proc.stderr or proc.stdout or "").strip()
        log("install attempt %d/%d failed rc=%s: %s" % (attempt, attempts, proc.returncode, last_err[-800:]))
    raise RuntimeError("atomcode install failed after %d attempts: %s" % (attempts, last_err[-800:] or "unknown"))


def is_logged_in(binary: str) -> bool:
    try:
        out = subprocess.run([binary, "status"], capture_output=True, text=True, timeout=40).stdout
    except Exception:  # noqa: BLE001
        return False
    return "Logged in as" in (out or "")


def status_info(binary: str) -> dict[str, Any]:
    try:
        out = subprocess.run([binary, "status", "--json"], capture_output=True, text=True, timeout=40).stdout
        data = json.loads(out or "{}")
        return {k: data.get(k) for k in ("authenticated", "codingplan_status")}
    except Exception:  # noqa: BLE001
        return {}


def login(binary: str, cookie: str, *, timeout_s: int = 180) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    proc = subprocess.Popen([binary, "login", "--no-telemetry"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    url = None
    deadline = time.time() + 60
    while time.time() < deadline:
        line = proc.stdout.readline() if proc.stdout else ""
        if not line:
            time.sleep(0.5)
            continue
        m = LOGIN_URL_RE.search(line)
        if m:
            url = m.group(0)
            break
    if not url:
        proc.kill()
        raise RuntimeError("login URL not printed")

    cookies = []
    for chunk in cookie.split(";"):
        chunk = chunk.strip()
        if chunk and "=" in chunk:
            name, value = chunk.split("=", 1)
            cookies.append({"name": name, "value": value, "domain": ".atomgit.com", "path": "/"})

    authorized = False
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--no-sandbox"])
        context = browser.new_context(user_agent=grow.USER_AGENT, locale="zh-CN")
        context.add_cookies(cookies)
        page = context.new_page()
        # 2026-12-31 起，直接用 cookie 打开 acs 授权链接会被重定向到 atomgit.com/login；
        # 先在同一个浏览器上下文里访问一次首页（已登录），让站点建立会话/下发 cookie，
        # 再打开授权链接就能正常进入“授权 AtomCode”页面。
        try:
            page.goto("https://atomgit.com/", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1500)
        except Exception as exc:  # noqa: BLE001
            print("warm-up homepage failed: %s" % str(exc)[:120])
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(4000)
        clicked = page.evaluate(
            """() => {
                const btn = [...document.querySelectorAll('button,a')]
                    .find(el => /^(Authorize|授权|同意授权)$/.test((el.innerText || '').trim()));
                if (!btn) return 'no-button';
                btn.click();
                return 'clicked';
            }"""
        )
        page.wait_for_timeout(4000)
        authorized = "success" in page.url or "Successful" in (page.content() or "")
        # 诊断：授权页没出现 Authorize 按钮时，记录页面实际内容，便于判断是登录态失效还是页面改版。
        try:
            debug = {
                "final_url": page.url[:300],
                "title": (page.title() or "")[:200],
                "text": re.sub(r"\s+", " ", page.inner_text("body") or "")[:700],
                "buttons": page.evaluate(
                    "() => [...document.querySelectorAll('button,a')].slice(0,12)"
                    ".map(el => ((el.innerText||el.getAttribute('aria-label')||'').trim()).slice(0,40))"
                ),
                "password_input": page.evaluate("() => !!document.querySelector('input[type=password]')"),
            }
        except Exception as exc:  # noqa: BLE001
            debug = {"debug_error": str(exc)[:120]}
        context.close()
        browser.close()

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if is_logged_in(binary):
            info = status_info(binary)
            if info.get("codingplan_status") not in (None, "not_authenticated"):
                break
            time.sleep(3)
            break
        time.sleep(5)
    logged = is_logged_in(binary)
    # login 在 OAuth 之后还会领取/写入 CodingPlan 模型配置（含 base_url）；
    # 立即 kill 会与配置落盘形成竞态，导致 chat 报 "relative URL without a base"。
    # 先等进程自行退出（最多 60s），超时再强制结束。
    try:
        proc.wait(timeout=60)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
    return {"url": url, "button": clicked, "authorized": authorized, "logged_in": logged,
            "page": debug, "status": status_info(binary)}


def web_conversation(cookie: str, prompt: str = WEB_PROMPT) -> dict[str, Any]:
    """在 AtomCode 网页工作台（atomgit.com/dashboard/atomcode）发一条完整会话。

    2027-01-01 实测：月度任务 month-use-atomcode 的结算判定是【网页工作台的完整会话】，
    CLI 对话（rc=0）不会结算（2026-12-24 起 CLI 对话一直未结算）。
    会话必须等 agent 回复完成后再关闭浏览器——提前退出会被服务端当作未完成丢弃。
    """
    from playwright.sync_api import sync_playwright

    jar = []
    for chunk in cookie.split(";"):
        chunk = chunk.strip()
        if chunk and "=" in chunk:
            name, value = chunk.split("=", 1)
            jar.append({"name": name, "value": value, "domain": ".atomgit.com", "path": "/"})
    result: dict[str, Any] = {"sent": False, "finished": False}
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, args=["--no-sandbox"])
            context = browser.new_context(user_agent=WEB_UA, locale="zh-CN")
            context.add_cookies(jar)
            page = context.new_page()
            try:
                page.goto(DASHBOARD_URL, wait_until="networkidle", timeout=60000)
                page.wait_for_timeout(3500)
                new_btn = page.query_selector("text=新对话")
                if new_btn:
                    new_btn.click()
                    page.wait_for_timeout(1500)
                box = page.query_selector("textarea")
                if not box or not box.is_visible():
                    result["error"] = "textarea not found"
                    return result
                box.click()
                box.fill(prompt)
                page.keyboard.press("Enter")
                result["sent"] = True
                deadline = time.time() + 300
                while time.time() < deadline:
                    page.wait_for_timeout(5000)
                    body = re.sub(r"\s+", " ", page.inner_text("body") or "")
                    if "执行中" not in body:
                        result["finished"] = True
                        break
                result["waited_s"] = int(300 - max(0, deadline - time.time()))
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)[:200]
    return result


def chat(binary: str, prompt: str, *, timeout_s: int = 120, attempts: int = 3) -> dict[str, Any]:
    """跑一次 headless 对话；首次 rc!=0 多为登录态刚建立时的瞬时失败，短暂退避后重试。"""
    started = time.time()
    errors: list[str] = []
    proc = None
    stderr = ""
    for attempt in range(1, attempts + 1):
        proc = subprocess.run([binary, "-p", prompt, "--no-telemetry", "--output-format", "text"],
                              capture_output=True, text=True, timeout=timeout_s)
        stderr = (proc.stderr or "").strip()
        if proc.returncode == 0:
            if errors:
                log("chat succeeded on attempt %d/%d" % (attempt, attempts))
            return {"rc": 0, "reply": (proc.stdout or "").strip()[:2000],
                    "elapsed": int(time.time() - started), "stderr": stderr[-600:],
                    "attempts": attempt, "errors": errors}
        errors.append("attempt %d rc=%s: %s" % (attempt, proc.returncode, stderr[-300:]))
        log("chat attempt %d/%d failed rc=%s: %s" % (attempt, attempts, proc.returncode, stderr[-600:]))
        if attempt < attempts:
            time.sleep(3)
    return {"rc": proc.returncode if proc else 1, "reply": (proc.stdout or "").strip()[:2000] if proc else "",
            "elapsed": int(time.time() - started), "stderr": stderr[-600:],
            "attempts": attempts, "errors": errors}


def load_state() -> dict:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return {}


def save_state(state: dict) -> None:
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=1, sort_keys=True)
    except Exception:  # noqa: BLE001
        pass


def today_tag() -> str:
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")


def codingplan_remaining(cookie: str) -> Optional[int]:
    """读 CodingPlan 剩余天数（7 天一轮）；页面拿不到就返回 None。"""
    from playwright.sync_api import sync_playwright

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
        page.goto(CODINGPLAN_URL, wait_until="domcontentloaded")
        page.wait_for_timeout(5000)
        text = page.evaluate("() => document.body.innerText")
        context.close()
        browser.close()
    match = REMAIN_RE.search(text or "")
    return int(match.group(1)) if match else None


def run(*, env: Optional[Mapping[str, str]] = None) -> int:
    values = env if env is not None else os.environ
    try:
        cookie = normalize_cookie(grow.load_cookie(values))
        base_url = grow.resolve_base_url(values)
    except grow.ConfigError as exc:
        grow.emit({"provider": grow.PROVIDER, "task": "atomcode", "result": "CONFIG_ERROR",
                   "ok": False, "message": str(exc)})
        return 2

    import requests
    session = requests.Session()
    try:
        tasks = fetch_tasks(session, cookie, base_url)
    except Exception as exc:  # noqa: BLE001
        grow.emit({"provider": grow.PROVIDER, "task": "atomcode", "result": "API_ERROR",
                   "ok": False, "message": str(exc)[:200]})
        return 1
    finally:
        session.close()

    task = tasks.get(TASK_NAME)
    report: dict[str, Any] = {"provider": grow.PROVIDER, "task": "atomcode"}

    # ---- 月度任务结算跟踪 ----
    # status 含义：0=已完成待领取，1=已领取，2=未完成。task 不在列表 = 已领取/不存在。
    # 只要本任务是“未完成”，就记下首次发现时间（monthly_pending_since）；
    # 对话发出后服务端结算可能延迟，这里持续跟踪，超过 OVERDUE_HOURS 仍未结算则判失败告警。
    state = load_state()
    if task is not None and task.get("status") == 2:
        state.setdefault("monthly_pending_since", int(time.time()))
    else:
        state.pop("monthly_pending_since", None)
    save_state(state)
    if task is not None and task.get("status") == 2:
        since = state.get("monthly_pending_since")
        if since:
            hours = (time.time() - since) / 3600.0
            report["monthly_pending_hours"] = round(hours, 1)
            if hours >= OVERDUE_HOURS:
                report["monthly_overdue"] = True

    # 精确感知 CodingPlan 7 天到期点（秒级），替代页面文本正则；
    # 若本档恰好落在到期前 15 分钟内，就在 runner 内守候到过期后 5 秒再 login，
    # 让自动领取紧贴 expires_at，避免提前领（不延长）或空等下一档 cron。
    usage = codingplan.fetch_usage(cookie)
    report["codingplan"] = usage
    report["codingplan_assessment"] = codingplan.assess(usage)
    if not usage.get("error"):
        old_claimed = usage.get("claimed_at")
        if codingplan.wait_for_expiry(usage):
            log("waited until CodingPlan expiry; re-reading usage")
            report["codingplan_wait"] = True
            usage = codingplan.fetch_usage(cookie)
            report["codingplan_after_wait"] = usage
        report["codingplan_assessment"] = codingplan.assess(usage)
    else:
        old_claimed = None

    def confirm_renewal() -> None:
        after = codingplan.wait_for_settled_claim(cookie, old_claimed)
        report["codingplan_renewal"] = {
            "renewed": after["renewed"],
            "claimed_at": after["claimed_at"],
            "expires_at": after["expires_at"],
        }

    if task is None:
        # 成长任务已领：CodingPlan 是 7 天窗口，但按天尝试一次，避免漏窗口
        state = load_state()
        remain = usage.get("remaining_days") if not usage.get("error") else codingplan_remaining(cookie)
        report["codingplan_remaining"] = remain
        if state.get("last_attempt") == today_tag() and state.get("last_chat") == 0 \
                and not report["codingplan_assessment"].get("needs_renew"):
            report.update({"result": "SKIP", "ok": True,
                           "message": "already attempted today, remaining=%s/7d" % remain})
            grow.emit(report)
            return 0
        report["daily_attempt"] = True
    if task is not None and task.get("status") == 0:  # 已完成待领
        try:
            session = requests.Session()
            claim_task(session, cookie, base_url, int(task["task_id"]))
            session.close()
            report.update({"result": "CLAIMED", "ok": True, "score": task.get("score")})
        except Exception as exc:  # noqa: BLE001
            report.update({"result": "CLAIM_ERROR", "ok": False, "message": str(exc)[:160]})
        grow.emit(report)
        return 0 if report.get("ok") else 1

    binary = find_binary(str(values.get("ATOMCODE_BIN") or "").strip() or None)
    try:
        if binary_version(binary) != PINNED_VERSION.lstrip("v"):
            binary = install_binary()
        report["binary"] = binary
        report["cli_version"] = binary_version(binary)
        report["status"] = status_info(binary)
        # 全新 runner 本地必然未登录；即便已登录，只要 CodingPlan 已过期也强制 login 触发自动重领
        if not is_logged_in(binary) or report["codingplan_assessment"].get("needs_renew"):
            report["login"] = login(binary, cookie)
            if not report["login"].get("logged_in"):
                report.update({"result": "LOGIN_FAILED", "ok": False})
                grow.emit(report)
                return 1
            confirm_renewal()
        prompt = str(values.get("ATOMCODE_PROMPT") or DEFAULT_PROMPT)
        report["chat"] = chat(binary, prompt)
        if report["chat"].get("rc") != 0 and "relative URL without a base" in (report["chat"].get("stderr") or ""):
            log("chat failed due to missing base URL; re-login and retry once")
            report["relogin"] = login(binary, cookie)
            confirm_renewal()
            report["chat"] = chat(binary, prompt)
        st = load_state()
        st.update({"last_attempt": today_tag(), "last_chat": report["chat"].get("rc")})
        # 对话成功后回查月度任务是否已结算（服务端结算可能延迟几分钟到几小时）；
        # 结算成“待领取”就直接领取掉。
        if report["chat"].get("rc") == 0 and task is not None and task.get("status") == 2:
            settled = False
            deadline = time.time() + SETTLE_WAIT_SECONDS
            while time.time() < deadline:
                time.sleep(SETTLE_POLL_INTERVAL)
                try:
                    s2 = requests.Session()
                    t2 = fetch_tasks(s2, cookie, base_url).get(TASK_NAME)
                    s2.close()
                except Exception:  # noqa: BLE001
                    continue
                if t2 is None or t2.get("status") != 2:
                    settled = True
                    if t2 is not None and t2.get("status") == 0:
                        try:
                            s3 = requests.Session()
                            claim_task(s3, cookie, base_url, int(t2["task_id"]))
                            s3.close()
                            report["monthly_claim_after_chat"] = True
                        except Exception:  # noqa: BLE001
                            pass
                    break
            if not settled:
                # CLI 对话不参与结算判定：补发一条网页工作台完整会话（2027-01-01 实测有效）
                wc = web_conversation(cookie, WEB_PROMPT)
                report["web_conversation"] = wc
                if wc.get("finished"):
                    deadline2 = time.time() + SETTLE_WAIT_SECONDS
                    while time.time() < deadline2:
                        time.sleep(SETTLE_POLL_INTERVAL)
                        try:
                            s2 = requests.Session()
                            t2 = fetch_tasks(s2, cookie, base_url).get(TASK_NAME)
                            s2.close()
                        except Exception:  # noqa: BLE001
                            continue
                        if t2 is None or t2.get("status") != 2:
                            settled = True
                            if t2 is not None and t2.get("status") == 0:
                                try:
                                    s3 = requests.Session()
                                    claim_task(s3, cookie, base_url, int(t2["task_id"]))
                                    s3.close()
                                    report["monthly_claim_after_chat"] = True
                                except Exception:  # noqa: BLE001
                                    pass
                            break
            report["monthly_settled"] = settled
            if settled:
                st.pop("monthly_pending_since", None)
            else:
                st.setdefault("monthly_pending_since", int(time.time()))
                report["monthly_settlement_note"] = "chat sent but task not settled yet; will re-check next run"
        save_state(st)
        report.update({"result": "OK", "ok": report["chat"].get("rc") == 0})
    except Exception as exc:  # noqa: BLE001
        report.update({"result": "ERROR", "ok": False, "message": str(exc)[:200]})
        grow.emit(report)
        return 1
    grow.emit(report)
    if report.get("monthly_overdue"):
        log("monthly task unsettled for >= %sh; report failure for alert" % OVERDUE_HOURS)
        return 1
    return 0 if report.get("ok") else 1


def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    argparse.ArgumentParser(description="AtomCode 月度任务：安装登录 + 一次对话").parse_args(argv)
    return run()


if __name__ == "__main__":
    sys.exit(main())