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
