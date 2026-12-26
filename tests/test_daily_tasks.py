import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import atomgit_grow as grow
import daily_tasks as dt


COOKIE = "GITCODE_ACCESS_TOKEN=acc123; GITCODE_REFRESH_TOKEN=ref456"


class DailyTasksTests(unittest.TestCase):
    def test_claim_all_uses_one_click_endpoint(self):
        with patch.object(grow, "_request", return_value=(True, 200)) as req:
            result = dt.claim_all(None, COOKIE, "https://web-api.atomgit.com")
        self.assertTrue(result)
        self.assertEqual("POST", req.call_args.args[1])
        self.assertEqual("https://web-api.atomgit.com/uc/api/v1/task/claim-all", req.call_args.args[2])
        self.assertEqual("web", req.call_args.kwargs["headers"]["X-Platform"])

    def test_commit_daily_update_falls_back_to_put_when_file_exists(self):
        calls = []

        def fake_call(session, cookie, method, url, *, params=None, body=None):
            calls.append((method, url))
            if method == "GET":
                return {"content": [{"id": 123, "default_branch": "main",
                                     "name_with_namespace": "adgykun/demo"}]}
            if method == "POST":
                raise grow.APIError("HTTP_ERROR", "操作失败，因为daily-update.md已经存在")
            return {"file_path": "daily-update.md"}

        with patch.object(dt, "_call", side_effect=fake_call):
            name = dt.commit_daily_update(None, COOKIE, "https://web-api.atomgit.com")
        self.assertEqual("adgykun/demo", name)
        self.assertEqual(["GET", "POST", "PUT"], [m for m, _ in calls])
        self.assertTrue(calls[-1][1].endswith("/api/v2/projects/123/repository/files"))

    def test_run_prefers_claim_all_over_per_task_claim(self):
        tasks = {
            "daily-view-recommended": {"task_id": 59, "status": 0, "score": 10},
            "daily-invite-share": {"task_id": 58, "status": 1, "score": 10},
        }
        with patch.object(grow, "load_cookie", return_value=COOKIE), \
             patch.object(grow, "resolve_base_url", return_value="https://web-api.atomgit.com"), \
             patch.object(grow, "emit"), \
             patch.object(dt, "fetch_tasks", return_value=tasks), \
             patch.object(dt, "claim_all", return_value=True) as all_call, \
             patch.object(dt, "claim_task") as one_call:
            code = dt.run()
            report = grow.emit.call_args.args[0]
        self.assertEqual(0, code)
        all_call.assert_called_once()
        one_call.assert_not_called()
        self.assertTrue(report["claim_all"])
        self.assertEqual([{"task": "daily-view-recommended", "score": 10}], report["claimed"])

    def test_run_falls_back_to_per_task_claim(self):
        tasks = {"daily-view-recommended": {"task_id": 59, "status": 0, "score": 10}}
        with patch.object(grow, "load_cookie", return_value=COOKIE), \
             patch.object(grow, "resolve_base_url", return_value="https://web-api.atomgit.com"), \
             patch.object(grow, "emit"), \
             patch.object(dt, "fetch_tasks", return_value=tasks), \
             patch.object(dt, "claim_all", side_effect=grow.APIError("HTTP_ERROR", "HTTP 500")), \
             patch.object(dt, "claim_task", return_value=True) as one_call:
            code = dt.run()
            report = grow.emit.call_args.args[0]
        self.assertEqual(0, code)
        one_call.assert_called_once()
        self.assertIn("claim_all_error", report)
        self.assertEqual([{"task": "daily-view-recommended", "score": 10}], report["claimed"])
        self.assertNotIn("claim_errors", report)


if __name__ == "__main__":
    unittest.main()
