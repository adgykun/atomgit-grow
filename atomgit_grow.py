#!/usr/bin/env python3
"""AtomGit 成长中心每日签到与奖励领取。

机制（2026-12-23 实测）：
    基址 https://web-api.gitcode.com，凭据为 cookie 中的
    GITCODE_ACCESS_TOKEN / GITCODE_REFRESH_TOKEN（JWT）。
    - GET  /uc/api/v1/task/sign_status            查今日签到状态
    - POST /uc/api/v1/task/sign-in                签到
    - GET  /uc/api/v1/task/v2/uncompleted?limit=N 未完成任务
    - GET  /uc/api/v1/task/unclaimed             未领取奖励
    - POST /uc/api/v1/user/token/refresh?refresh_token=X
         + Authorization: Bearer <access>        登录态续期（返回新 access+refresh）

只自动做两件安全的事：每日签到、领取已完成任务奖励。
Star / 发文章 / 发布作品等"真实社区行为"任务不自动化（刷分易封号）。

凭据只从环境变量或本地忽略文件读取，绝不打印：
    ATOMGIT_COOKIE      完整 cookie 串（含 GITCODE_ACCESS_TOKEN/GITCODE_REFRESH_TOKEN）
    ATOMGIT_COOKIE_FILE 本地文件路径；未设置时尝试 ~/.atomgit-cookie
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from typing import Any, Callable, Mapping, Optional

import requests

PROVIDER = "atomgit"
BASE_URL_ENV = "ATOMGIT_BASE_URL"
DEFAULT_BASE_URL = "https://web-api.gitcode.com"
COOKIE_ENV = "ATOMGIT_COOKIE"
COOKIE_FILE_ENV = "ATOMGIT_COOKIE_FILE"
DEFAULT_COOKIE_FILE = os.path.join(os.path.expanduser("~"), ".atomgit-cookie")

SIGN_STATUS_PATH = "/uc/api/v1/task/sign_status"
SIGN_IN_PATH = "/uc/api/v1/task/sign-in"
UNCOMPLETED_PATH = "/uc/api/v1/task/v2/uncompleted"
UNCLAIMED_PATH = "/uc/api/v1/task/unclaimed"
TOKEN_REFRESH_PATH = "/uc/api/v1/user/token/refresh"

REQUEST_TIMEOUT = 20
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/130.0.0.0 Safari/537.36"
)


class ConfigError(ValueError):
    """Configuration or credential input error."""


class APIError(RuntimeError):
    """Classified request failure."""

    def __init__(self, result: str, message: str, *, http_status: Optional[int] = None):
        super().__init__(message)
        self.result = result
        self.message = message
        self.http_status = http_status


def emit(payload: Mapping[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str), flush=True)


def load_cookie(env: Optional[Mapping[str, str]] = None) -> str:
    values = os.environ if env is None else env
    raw = str(values.get(COOKIE_ENV, "") or "").strip()
    if not raw:
        configured_path = str(values.get(COOKIE_FILE_ENV, "") or "").strip()
        path = configured_path or DEFAULT_COOKIE_FILE
        if configured_path or os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    raw = handle.read().strip()
            except OSError as exc:
                raise ConfigError("cannot read cookie file: %s" % exc) from exc
    if not raw:
        raise ConfigError("ATOMGIT_COOKIE or ATOMGIT_COOKIE_FILE is not configured")
    if "GITCODE_ACCESS_TOKEN" not in raw:
        raise ConfigError("cookie is missing GITCODE_ACCESS_TOKEN; re-login required")
    return raw


def _access_token(cookie: str) -> str:
    m = re.search(r"GITCODE_ACCESS_TOKEN=([^;]+)", cookie)
    return m.group(1) if m else ""


def _refresh_token(cookie: str) -> str:
    m = re.search(r"GITCODE_REFRESH_TOKEN=([^;]+)", cookie)
    return m.group(1) if m else ""


def _headers(cookie: str, base_url: str, *, post: bool = False) -> dict[str, str]:
    headers = {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
        "Referer": "https://atomgit.com/",
        "Origin": "https://atomgit.com",
        "X-Platform": "web",
        "X-App-Version": "0",
        "X-App-Channel": "gitcode-fe",
        "Cookie": cookie,
    }
    access = _access_token(cookie)
    if access:
        headers["Authorization"] = "Bearer " + access
    if post:
        headers["Content-Type"] = "application/json"
    return headers


# 上游偶发返回 HTML 维护/限流页（HTTP 200 但非 JSON）或 5xx/429，属于瞬时故障，
# 退避重试即可自愈，不应整档失败并触发告警。
REQUEST_RETRIES = 3
RETRY_DELAYS = (2, 6)
RETRYABLE_HTTP_STATUS = frozenset({429, 500, 502, 503, 504})


def _request(
    session: requests.Session,
    method: str,
    url: str,
    *,
    headers: Mapping[str, str],
    params: Optional[Mapping[str, Any]] = None,
    json_body: Optional[Mapping[str, Any]] = None,
) -> tuple[Any, int]:
    last_exc: Optional[APIError] = None
    for attempt in range(1, REQUEST_RETRIES + 1):
        try:
            response = session.request(
                method, url, headers=dict(headers), params=params,
                json=dict(json_body or {}), timeout=REQUEST_TIMEOUT, allow_redirects=False,
            )
        except requests.RequestException as exc:
            last_exc = APIError("NETWORK_ERROR", "network request failed: %s" % exc)
            if attempt < REQUEST_RETRIES:
                time.sleep(RETRY_DELAYS[attempt - 1])
                continue
            raise last_exc from exc

        status_code = int(getattr(response, "status_code", 0) or 0)
        if status_code in (401, 403):
            raise APIError("AUTH_EXPIRED", "login expired (HTTP %d)" % status_code, http_status=status_code)
        if status_code >= 400:
            body_snippet = (getattr(response, "text", "") or "").strip().replace("\n", " ")[:200]
            last_exc = APIError("HTTP_ERROR", "HTTP %d: %s" % (status_code, body_snippet), http_status=status_code)
            if status_code in RETRYABLE_HTTP_STATUS and attempt < REQUEST_RETRIES:
                time.sleep(RETRY_DELAYS[attempt - 1])
                continue
            raise last_exc

        text = getattr(response, "text", "") or ""
        try:
            payload = response.json()
        except ValueError:
            snippet = text.strip().replace("\n", " ")[:200] or "empty"
            ctype = (getattr(response, "headers", {}) or {}).get("Content-Type", "")
            last_exc = APIError(
                "INVALID_JSON",
                "response is not JSON (content-type=%s, body=%s)" % (ctype or "unknown", snippet),
                http_status=status_code,
            )
            if attempt < REQUEST_RETRIES:
                time.sleep(RETRY_DELAYS[attempt - 1])
                continue
            raise last_exc
        return payload, status_code
    raise last_exc or APIError("UNKNOWN_ERROR", "request failed")


def _normalize_base_url(base_url: str) -> str:
    text = str(base_url or "").strip().rstrip("/")
    if not text.startswith("https://") and not text.startswith("http://"):
        raise ConfigError("ATOMGIT_BASE_URL must be an http(s) URL")
    return text


def resolve_base_url(env: Optional[Mapping[str, str]] = None) -> str:
    values = os.environ if env is None else env
    return _normalize_base_url(values.get(BASE_URL_ENV, DEFAULT_BASE_URL))


def make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"Accept": "application/json", "User-Agent": USER_AGENT})
    return session


def check_sign_status(session: requests.Session, cookie: str, base_url: str) -> dict[str, Any]:
    payload, _ = _request(session, "GET", base_url + SIGN_STATUS_PATH, headers=_headers(cookie, base_url))
    return payload if isinstance(payload, dict) else {}


def do_sign_in(session: requests.Session, cookie: str, base_url: str) -> Any:
    payload, _ = _request(session, "POST", base_url + SIGN_IN_PATH, headers=_headers(cookie, base_url, post=True))
    return payload


def fetch_uncompleted(session: requests.Session, cookie: str, base_url: str, limit: int = 20) -> Any:
    payload, _ = _request(session, "GET", base_url + UNCOMPLETED_PATH, headers=_headers(cookie, base_url), params={"limit": limit})
    return payload


def fetch_unclaimed(session: requests.Session, cookie: str, base_url: str) -> Any:
    payload, _ = _request(session, "GET", base_url + UNCLAIMED_PATH, headers=_headers(cookie, base_url))
    return payload


def refresh_token(session: requests.Session, cookie: str, base_url: str) -> tuple[Optional[str], Optional[str]]:
    """Slide the login session forward. Returns (new_cookie, error)."""
    refresh = _refresh_token(cookie)
    if not refresh:
        return None, "no refresh_token in cookie"
    url = base_url + TOKEN_REFRESH_PATH
    try:
        payload, _ = _request(
            session, "POST", url,
            headers=_headers(cookie, base_url),
            params={"refresh_token": refresh},
        )
    except APIError as exc:
        return None, str(exc)
    if not isinstance(payload, dict):
        return None, "refresh returned non-dict"
    new_access = str(payload.get("access_token") or "").strip()
    new_refresh = str(payload.get("refresh_token") or "").strip()
    if not new_access:
        return None, "refresh returned no access_token"
    parts = []
    for item in cookie.split(";"):
        item = item.strip()
        if item.startswith("GITCODE_ACCESS_TOKEN="):
            parts.append("GITCODE_ACCESS_TOKEN=" + new_access)
        elif item.startswith("GITCODE_REFRESH_TOKEN=") and new_refresh:
            parts.append("GITCODE_REFRESH_TOKEN=" + new_refresh)
        elif item:
            parts.append(item)
    if not any(p.startswith("GITCODE_ACCESS_TOKEN=") for p in parts):
        parts.append("GITCODE_ACCESS_TOKEN=" + new_access)
    if new_refresh and not any(p.startswith("GITCODE_REFRESH_TOKEN=") for p in parts):
        parts.append("GITCODE_REFRESH_TOKEN=" + new_refresh)
    return "; ".join(parts), None


def _append_refresh(
    session: requests.Session,
    cookie: str,
    base_url: str,
    result: dict[str, Any],
) -> None:
    """Attempt token refresh even when sign-in failed, so login state stays alive."""
    try:
        new_cookie, refresh_error = refresh_token(session, cookie, base_url)
    except Exception as exc:  # noqa: BLE001
        new_cookie, refresh_error = None, str(exc)
    result["refreshed"] = bool(new_cookie)
    if new_cookie:
        result["new_cookie"] = new_cookie
    else:
        result["refresh_error"] = refresh_error


ALREADY_SIGNED_MARKERS = ("今日已签到", "已经签到", "已签到", "already signed in",
                          "\\u4eca\\u65e5\\u5df2\\u7b7e\\u5230")


def is_already_signed_error(exc: APIError) -> bool:
    """服务端在 sign-in 接口返回「今日已签到」：状态查询与签到接口竞态，业务上已成功。"""
    msg = exc.message or ""
    return any(marker in msg for marker in ALREADY_SIGNED_MARKERS)


def run(
    *,
    env: Optional[Mapping[str, str]] = None,
    session_factory: Callable[[], requests.Session] = make_session,
    output: Callable[[Mapping[str, Any]], None] = emit,
) -> int:
    try:
        cookie = load_cookie(env)
        base_url = resolve_base_url(env)
    except ConfigError as exc:
        output({"provider": PROVIDER, "result": "CONFIG_ERROR", "ok": False, "message": str(exc)})
        return 2

    session = session_factory()
    try:
        try:
            status = check_sign_status(session, cookie, base_url)
        except APIError as exc:
            result = {"provider": PROVIDER, "result": exc.result, "ok": False,
                      "message": exc.message, "http_status": exc.http_status}
            _append_refresh(session, cookie, base_url, result)
            output(result)
            return 2 if exc.result == "AUTH_EXPIRED" else 1

        already = bool(status.get("is_sign_in"))
        signed = False
        sign_msg = ""
        if already:
            sign_msg = "already signed in today"
        else:
            try:
                do_sign_in(session, cookie, base_url)
                signed = True
                sign_msg = "signed in"
            except APIError as exc:
                # check_sign_status 报未签到、do_sign_in 却回「今日已签到」：
                # 上游状态缓存竞态，实际业务已成功，不能当异常推飞书。
                if is_already_signed_error(exc):
                    already = True
                    signed = False
                    sign_msg = "already signed in today (server reported duplicate sign-in)"
                else:
                    result = {"provider": PROVIDER, "result": exc.result, "ok": False,
                              "message": "sign-in failed: %s" % exc.message, "http_status": exc.http_status}
                    _append_refresh(session, cookie, base_url, result)
                    output(result)
                    return 1

        unclaimed = None
        try:
            unclaimed = fetch_unclaimed(session, cookie, base_url)
        except APIError:
            pass

        result = {
            "provider": PROVIDER,
            "result": "OK",
            "ok": True,
            "message": sign_msg,
            "signed": signed,
            "already_signed": already,
            "sign_scores": status.get("scores"),
            "unclaimed": unclaimed,
        }
        _append_refresh(session, cookie, base_url, result)
        output(result)
        return 0
    finally:
        close = getattr(session, "close", None)
        if callable(close):
            close()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="AtomGit growth-center daily sign-in")
    parser.parse_args(argv)
    return run()


if __name__ == "__main__":
    sys.exit(main())