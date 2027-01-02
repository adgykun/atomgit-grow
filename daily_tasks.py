#!/usr/bin/env python3
"""AtomGit 成长中心「每日刷新」任务：每日 Star / 每日更新项目 / 领取奖励。

与 atomgit_grow.py 配套使用：后者负责签到 + 登录态续期，本脚本补上其余可自动化的
每日任务，并在最后把「已完成待领取」的任务统一领掉。

实测（2026-12-24）：
    每日任务完成由平台事件统计，其中三类可以由接口直接触发：
      POST /api/v2/projects/{id}/star                  → daily-star-project
      POST /api/v2/projects/{id}/repository/files       → daily-update-project
    领奖：POST /uc/api/v1/task/claim-all（一键领取，逐项 /uc/api/v1/task/{task_id}/points 兜底）

不做的两项（前端点击事件，接口不计分，需人工 1 次点击）：
    每日分享（成长中心 → 邀请好友 → 复制邀请链接）
    每日查看热门/推荐（/?p=seo 推荐模块点项目标题）

凭据：沿用 atomgit_grow.py 的 ATOMGIT_COOKIE / ATOMGIT_COOKIE_FILE，绝不打印。
输出：一行 JSON（eat 进 atomgit-report.jsonl 供 CI 汇总）。
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional

import atomgit_grow as grow

UNCOMPLETED_PATH = "/uc/api/v1/task/v2/uncompleted"
CLAIM_ALL_PATH = "/uc/api/v1/task/claim-all"
CLAIM_PATH = "/uc/api/v1/task/%d/points"
STAR_PATH = "/api/v2/projects/%d/star"
MY_PROJECTS_PATH = "/api/v2/projects/user/projects"
COMMIT_PATH = "/api/v2/projects/%d/repository/files"
HOT_PROJECTS_PATH = "/api/v2/projects"

STATUS_DONE_UNCLAIMED = 0
STATUS_CLAIMED = 1
STATUS_TODO = 2

DAILY_STAR = "daily-star-project"
DAILY_UPDATE = "daily-update-project"

# CANN 专属积分任务：给 CANN 组织下未 star 过的项目点 Star，每个 +50 CANN 积分
# （独立于通用积分，可兑换 NPU 算力卡时；同一项目不重复发放）。
CANN_GROUP = "CANN"
GROUP_PROJECTS_PATH = "/api/v2/groups/%s/projects" % CANN_GROUP
USER_STARRED_PATH = "/api/v2/projects/profile/%s/projects"
CANN_STAR_PER_DAY = int(os.environ.get("CANN_STAR_PER_DAY", "10") or 10)
CANN_STAR_STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cann-star-state.json")

EXTRA_HEADERS = {
    "X-Platform": "web",
    "X-App-Version": "0",
    "X-App-Channel": "gitcode-fe",
    "X-Device-Type": "pc",
    "X-Device-ID": "unknown",
    "X-Network-Type": "4g",
    "X-OS-Version": "Windows 10",
}


def normalize_cookie(raw: str) -> str:
    """Netscape cookie 文件 / Cookie 串都接受，统一转成 name=value; ... 形式。"""
    text = raw.strip()
    if "\t" in text and "GITCODE_ACCESS_TOKEN=" not in text:
        pairs = []
        for line in text.splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            fields = line.split("\t")
            if len(fields) >= 7:
                pairs.append("%s=%s" % (fields[5], fields[6]))
        return "; ".join(pairs)
    return text


def _headers(cookie: str, *, post: bool = False) -> dict[str, str]:
    headers = dict(grow._headers(cookie, "", post=post))
    headers.update(EXTRA_HEADERS)
    return headers


def _call(session, cookie: str, method: str, url: str, *,
          params: Optional[Mapping[str, Any]] = None,
          body: Optional[Mapping[str, Any]] = None) -> Any:
    payload, _ = grow._request(
        session, method, url,
        headers=_headers(cookie, post=method.upper() != "GET"),
        params=params, json_body=body,
    )
    return payload


def fetch_tasks(session, cookie: str, base_url: str) -> dict[str, dict[str, Any]]:
    payload = _call(session, cookie, "GET", base_url + UNCOMPLETED_PATH,
                    params={"limit": 100})
    tasks: dict[str, dict[str, Any]] = {}
    for group in ("starter_task", "daily_task", "normal_task"):
        for task in (payload.get(group) or []) if isinstance(payload, dict) else []:
            name = task.get("name")
            if name and name not in tasks:
                tasks[name] = task
    return tasks


def claim_all(session, cookie: str, base_url: str) -> Any:
    """对应成长中心「一键领取」按钮（2026-12-25 实测），无请求体，返回 true。"""
    return _call(session, cookie, "POST", base_url + CLAIM_ALL_PATH)


def claim_task(session, cookie: str, base_url: str, task_id: int) -> Any:
    return _call(session, cookie, "POST", base_url + CLAIM_PATH % task_id)


def _username(cookie: str) -> str:
    match = re.search(r"GitCodeUserName=([^;]+)", cookie)
    return (match.group(1) if match else "") or ""


def _starred_ids(session, cookie: str, base_url: str) -> set:
    """当前账号已 Star 的全部项目 id（分页拉全）。"""
    user = _username(cookie)
    ids: set = set()
    if not user:
        return ids
    for page in range(1, 12):
        payload = _call(session, cookie, "GET", base_url + USER_STARRED_PATH % user,
                        params={"user_name": user, "page": page, "per_page": 100,
                                "visibility": "", "repo_type": 0, "repo_query_type": "starred"})
        items = (payload or {}).get("content") or [] if isinstance(payload, dict) else []
        for it in items:
            if it.get("id") is not None:
                ids.add(int(it["id"]))
        if len(items) < 100:
            break
    return ids


def _cann_projects(session, cookie: str, base_url: str) -> list:
    """CANN 组织下全部项目（分页拉全）。"""
    out = []
    for page in range(1, 12):
        payload = _call(session, cookie, "GET", base_url + GROUP_PROJECTS_PATH,
                        params={"page": page, "per_page": 100})
        items = (payload or {}).get("content") or [] if isinstance(payload, dict) else []
        out.extend(items)
        if len(items) < 100:
            break
    return out


def star_cann_projects(session, cookie: str, base_url: str, limit: Optional[int] = None) -> dict:
    """给 CANN 组织下未 Star 的项目点 Star（每天最多 limit 个，逐项目自动去重）。

    每个新项目 +50 CANN 积分（2027-01-02 实测，流水 reason=Star 一个 CANN 项目）。
    先用「我的 Star 列表」做差集，保证绝不重复点（重复点会取消 Star 反而丢积分）。
    """
    limit = CANN_STAR_PER_DAY if limit is None else int(limit)
    today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    state = {}
    try:
        with open(CANN_STAR_STATE, "r", encoding="utf-8") as fh:
            state = json.load(fh)
    except Exception:  # noqa: BLE001
        state = {}
    if state.get("date") != today:
        state = {"date": today, "count": 0}
    used = int(state.get("count") or 0)
    remaining = max(0, limit - used)
    starred = _starred_ids(session, cookie, base_url)
    projects = _cann_projects(session, cookie, base_url)
    if remaining <= 0:
        return {"total_cann": len(projects), "starred_before": len(starred),
                "skipped": True, "note": "today quota reached (%d/%d)" % (used, limit),
                "picked": 0, "starred": [], "failed": []}
    candidates = [p for p in projects
                  if p.get("id") is not None and int(p["id"]) not in starred]
    done, failed = [], []
    for p in candidates[:remaining]:
        pid = int(p["id"])
        try:
            _call(session, cookie, "POST", base_url + STAR_PATH % pid, body={})
            done.append("%s(%s)" % (p.get("name_with_namespace") or p.get("name") or pid, pid))
        except Exception as exc:  # noqa: BLE001
            failed.append("%s: %s" % (pid, str(exc)[:80]))
    state["count"] = used + len(done)
    try:
        with open(CANN_STAR_STATE, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=1, sort_keys=True)
    except Exception:  # noqa: BLE001
        pass
    return {"total_cann": len(projects), "starred_before": len(starred),
            "picked": len(done), "starred": done, "failed": failed,
            "today_count": state["count"], "daily_limit": limit}


def star_hot_project(session, cookie: str, base_url: str) -> str:
    listing = _call(session, cookie, "GET", base_url + HOT_PROJECTS_PATH,
                    params={"page": 1, "per_page": 5, "order_by": "star_count"})
    items = (listing or {}).get("content") or []
    if not items:
        raise grow.APIError("NO_PROJECT", "hot project list is empty")
    target = items[0]
    _call(session, cookie, "POST", base_url + STAR_PATH % int(target["id"]), body={})
    return str(target.get("name_with_namespace") or target.get("name") or target["id"])


def commit_daily_update(session, cookie: str, base_url: str) -> str:
    mine = _call(session, cookie, "GET", base_url + MY_PROJECTS_PATH,
                 params={"page": 1, "per_page": 1})
    repos = (mine or {}).get("content") or []
    if not repos:
        raise grow.APIError("NO_REPO", "no repository owned by this account")
    repo = repos[0]
    stamp = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    body = {
        "file_path": "daily-update.md",
        "branch": repo.get("default_branch") or "main",
        "commit_message": "chore: daily update " + stamp,
        "content": "daily update %s\n" % stamp,
    }
    url = base_url + COMMIT_PATH % int(repo["id"])
    try:
        _call(session, cookie, "POST", url, body=body)
    except grow.APIError as exc:
        # POST 是「新建文件」：文件已存在会 400，此时改用 PUT 更新同一文件
        if "已经存在" not in exc.message and "exist" not in exc.message.lower():
            raise
        _call(session, cookie, "PUT", url, body=body)
    return str(repo.get("name_with_namespace") or repo.get("name") or repo["id"])


def wait_task_settled(session, cookie: str, base_url: str, name: str,
                      *, timeout_s: int = 90) -> Optional[int]:
    """等待任务从 2(未完成) 变为 0(待领) / 1(已完成)，平台结算有数十秒延迟。"""
    deadline = time.time() + timeout_s
    status = None
    while time.time() < deadline:
        try:
            task = fetch_tasks(session, cookie, base_url).get(name) or {}
            status = task.get("status")
            if status != STATUS_TODO:
                return status
        except grow.APIError:
            pass
        time.sleep(5)
    return status


def run(*, env: Optional[Mapping[str, str]] = None) -> int:
    try:
        cookie = normalize_cookie(grow.load_cookie(env))
        base_url = grow.resolve_base_url(env)
    except grow.ConfigError as exc:
        grow.emit({"provider": grow.PROVIDER, "result": "CONFIG_ERROR", "ok": False, "message": str(exc)})
        return 2

    session = grow.make_session()
    report: dict[str, Any] = {"provider": grow.PROVIDER, "result": "OK", "ok": True}
    try:
        try:
            tasks = fetch_tasks(session, cookie, base_url)
        except grow.APIError as exc:
            grow.emit({"provider": grow.PROVIDER, "result": exc.result, "ok": False,
                       "message": exc.message, "http_status": exc.http_status})
            return 2 if exc.result == "AUTH_EXPIRED" else 1

        actions: dict[str, Any] = {"skipped": []}

        if tasks.get(DAILY_STAR, {}).get("status") == STATUS_TODO:
            try:
                actions["star"] = star_hot_project(session, cookie, base_url)
            except grow.APIError as exc:
                actions["star_error"] = exc.message
        else:
            actions["skipped"].append(DAILY_STAR)

        if tasks.get(DAILY_UPDATE, {}).get("status") == STATUS_TODO:
            try:
                actions["commit"] = commit_daily_update(session, cookie, base_url)
                actions["commit_settled"] = wait_task_settled(session, cookie, base_url, DAILY_UPDATE)
            except grow.APIError as exc:
                actions["commit_error"] = exc.message
        else:
            actions["skipped"].append(DAILY_UPDATE)

        report["daily"] = actions

        # CANN 专属积分：每天给未 star 的 CANN 项目点 Star（+50 CANN 积分/个）
        if CANN_STAR_PER_DAY > 0:
            try:
                report["cann_star"] = star_cann_projects(session, cookie, base_url)
            except Exception as exc:  # noqa: BLE001
                report["cann_star_error"] = str(exc)[:160]

        pending = [(name, task) for name, task in tasks.items()
                   if task.get("status") == STATUS_DONE_UNCLAIMED]
        claimed, claim_errors = [], []
        # 优先走前端「一键领取」：一次领掉所有待领积分（包含未列在 uncompleted 里的任务）
        all_ok = False
        try:
            all_ok = claim_all(session, cookie, base_url) is not False
            report["claim_all"] = True
        except grow.APIError as exc:
            report["claim_all_error"] = exc.message
        if all_ok:
            claimed = [{"task": name, "score": task.get("score")} for name, task in pending]
        else:
            for name, task in pending:
                try:
                    claim_task(session, cookie, base_url, int(task["task_id"]))
                    claimed.append({"task": name, "score": task.get("score")})
                except grow.APIError as exc:
                    claim_errors.append({"task": name, "error": exc.message})
        report["claimed"] = claimed
        if claim_errors:
            report["claim_errors"] = claim_errors

        grow.emit(report)
        return 0
    finally:
        close = getattr(session, "close", None)
        if callable(close):
            close()


def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    argparse.ArgumentParser(description="AtomGit 每日 Star / 更新项目 / 领奖").parse_args(argv)
    return run()


if __name__ == "__main__":
    sys.exit(main())