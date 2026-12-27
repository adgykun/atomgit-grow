import json
import os
import tempfile
import time
import unittest
from unittest import mock
from unittest.mock import patch

import codingplan as cp
import codingplan_watch as watch


SAMPLE = {
    "codingplan_free": {
        "plan_name": "CodingPlan Lite-体验版",
        "status": 1,
        "claimed_at": "2026-12-26T15:20:58",
        "expires_at": "2027-01-02T15:20:58",
        "remaining_days": 6,
        "total_days": 7,
    },
    "current_usage": {
        "window_hours": 5,
        "reset_at": "2026-12-27T21:20:58",
        "usage_percent": 0,
    },
    "rate_limit_windows": [{"call_limit": 300, "calls_used": 2, "window_hours": 5}],
}


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload
        self.status_code = 200
        self.text = json.dumps(payload)

    def json(self):
        return self.payload


class CodingPlanTests(unittest.TestCase):
    def test_parse_bj_seconds(self):
        dt = cp.parse_bj("2026-12-26T15:20:58")
        self.assertEqual(dt.isoformat(), "2026-12-26T15:20:58+08:00")

    def test_fetch_usage_and_assess(self):
        fake = mock.MagicMock()
        fake.request.return_value = FakeResponse(SAMPLE)
        with patch.object(cp.grow, "_request", return_value=(SAMPLE, 200)):
            usage = cp.fetch_usage("cookie", session=fake)
        self.assertEqual(usage["claimed_at"], "2026-12-26T15:20:58")
        self.assertEqual(usage["expires_at"], "2027-01-02T15:20:58")
        self.assertEqual(usage["call_limit"], 300)
        self.assertFalse(cp.assess(usage, now_ts=usage["expires_ts"] - 3600)["expired"])
        self.assertTrue(cp.assess(usage, now_ts=usage["expires_ts"] + 1)["expired"])
        self.assertTrue(cp.assess(usage, now_ts=usage["expires_ts"] + 1)["needs_renew"])

    def test_wait_for_expiry_only_near_expiry(self):
        usage = {"expires_ts": 1000.0}
        slept = []
        self.assertTrue(cp.wait_for_expiry(usage, max_wait_s=900, now_ts=800.0, sleeper=slept.append))
        self.assertEqual(slept, [205.0])
        self.assertFalse(cp.wait_for_expiry(usage, max_wait_s=900, now_ts=99.0, sleeper=slept.append))
        self.assertFalse(cp.wait_for_expiry(usage, max_wait_s=900, now_ts=1001.0, sleeper=slept.append))

    def test_wait_for_settled_claim_detects_refresh(self):
        fetcher = lambda c: {
            "claimed_at": "2026-12-27T15:20:58",
            "expires_at": "2027-01-03T15:20:58",
        }
        res = cp.wait_for_settled_claim("cookie", "2026-12-26T15:20:58",
                                        sleeper=lambda _: None, fetcher=fetcher)
        self.assertTrue(res["renewed"])
        self.assertEqual(res["claimed_at"], "2026-12-27T15:20:58")

    def test_watch_dispatches_when_expired_and_alerts_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, ".codingplan-watch.json")
            expired = {"claimed_at": "2026-12-26T15:20:58", "expires_at": "2027-01-02T15:20:58",
                       "expires_ts": time.time() - 7200, "status": 1}
            with patch.object(watch, "STATE_FILE", state_path), \
                 patch.object(watch.grow, "load_cookie", return_value="GITCODE_ACCESS_TOKEN=fake"), \
                 patch.object(cp, "fetch_usage", return_value=expired), \
                 patch.object(watch, "dispatch_main", return_value=True) as dispatch, \
                 patch.object(watch, "send_feishu", return_value=True) as send, \
                 patch.dict("os.environ", {"FEISHU_WEBHOOK": "https://example.invalid/hook"}):
                self.assertEqual(watch.main(), 0)
                self.assertEqual(dispatch.call_count, 1)
                self.assertEqual(send.call_count, 1)
                self.assertEqual(watch.main(), 0)
                self.assertEqual(dispatch.call_count, 1)  # 30 分钟内不重复 dispatch
                self.assertEqual(send.call_count, 1)      # 同日不重复告警


if __name__ == "__main__":
    unittest.main()
