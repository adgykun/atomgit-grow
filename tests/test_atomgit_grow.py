import json
import sys
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import atomgit_grow


class FakeResponse:
    def __init__(self, payload, *, status_code=200, text=None):
        self.status_code = status_code
        self.payload = payload
        self.text = text if text is not None else json.dumps(payload)

    def json(self):
        if self.payload is None:
            raise ValueError("not json")
        return self.payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.closed = False

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if not self.responses:
            raise AssertionError("unexpected request: %s %s" % (method, url))
        return self.responses.pop(0)

    def close(self):
        self.closed = True


def factory_for(responses):
    sessions = []

    def factory():
        session = FakeSession(responses)
        sessions.append(session)
        return session

    factory.sessions = sessions
    return factory


COOKIE = "GITCODE_ACCESS_TOKEN=acc123; GITCODE_REFRESH_TOKEN=ref456; GitCodeUserName=adgykun"


class AtomGitGrowTests(unittest.TestCase):
    def test_load_cookie_requires_access_token(self):
        with self.assertRaises(atomgit_grow.ConfigError):
            atomgit_grow.load_cookie({"ATOMGIT_COOKIE": "GitCodeUserName=x"})

    def test_missing_cookie_is_config_error_exit_two(self):
        lines = []
        code = atomgit_grow.run(
            env={"ATOMGIT_COOKIE_FILE": "/nonexistent/.atomgit-cookie-x"},
            output=lines.append,
        )
        self.assertEqual(2, code)
        self.assertEqual("CONFIG_ERROR", lines[-1]["result"])

    def test_already_signed_in_skips_sign_in_and_refreshes(self):
        factory = factory_for([
            FakeResponse({"is_sign_in": True, "scores": [6, 6, 12]}),   # sign_status
            FakeResponse({}),                                            # unclaimed
            FakeResponse({"access_token": "newacc", "refresh_token": "newref"}),  # refresh
        ])
        lines = []
        code = atomgit_grow.run(
            env={"ATOMGIT_COOKIE": COOKIE},
            session_factory=factory,
            output=lines.append,
        )
        self.assertEqual(0, code)
        last = lines[-1]
        self.assertEqual("OK", last["result"])
        self.assertTrue(last["already_signed"])
        self.assertFalse(last["signed"])
        self.assertTrue(last["refreshed"])
        # 签到状态请求带了 Authorization Bearer 头
        headers = factory.sessions[0].calls[0][2]["headers"]
        self.assertEqual("Bearer acc123", headers["Authorization"])
        self.assertTrue(factory.sessions[0].closed)

    def test_not_signed_in_performs_sign_in(self):
        factory = factory_for([
            FakeResponse({"is_sign_in": False, "scores": [6]}),          # sign_status
            FakeResponse({}),                                            # sign-in
            FakeResponse({}),                                            # unclaimed
            FakeResponse({"access_token": "newacc", "refresh_token": "newref"}),  # refresh
        ])
        lines = []
        code = atomgit_grow.run(
            env={"ATOMGIT_COOKIE": COOKIE},
            session_factory=factory,
            output=lines.append,
        )
        self.assertEqual(0, code)
        last = lines[-1]
        self.assertTrue(last["signed"])
        self.assertFalse(last["already_signed"])
        # 第二个调用是 POST sign-in
        method, url, _ = factory.sessions[0].calls[1]
        self.assertEqual("POST", method)
        self.assertTrue(url.endswith(atomgit_grow.SIGN_IN_PATH))

    def test_duplicate_sign_in_400_is_treated_as_success(self):
        dup = FakeResponse(
            {"error_code": 400, "error_code_name": "BAD_REQUEST",
             "error_message": "今日已签到，明天记得来签到哦。"},
            status_code=400,
            text='{"error_code":400,"error_code_name":"BAD_REQUEST","error_message":"今日已签到，明天记得来签到哦。"}',
        )
        factory = factory_for([
            FakeResponse({"is_sign_in": False, "scores": [6]}),          # sign_status 滞后
            dup,                                                         # sign-in 报今日已签到
            FakeResponse({}),                                            # unclaimed
            FakeResponse({"access_token": "newacc", "refresh_token": "newref"}),  # refresh
        ])
        lines = []
        code = atomgit_grow.run(
            env={"ATOMGIT_COOKIE": COOKIE},
            session_factory=factory,
            output=lines.append,
        )
        self.assertEqual(0, code)
        last = lines[-1]
        self.assertEqual("OK", last["result"])
        self.assertTrue(last["ok"])
        self.assertTrue(last["already_signed"])
        self.assertFalse(last["signed"])
        self.assertTrue(last["refreshed"])

    def test_auth_expired_returns_exit_two(self):
        factory = factory_for([FakeResponse({"error": "x"}, status_code=401)])
        lines = []
        code = atomgit_grow.run(
            env={"ATOMGIT_COOKIE": COOKIE},
            session_factory=factory,
            output=lines.append,
        )
        self.assertEqual(2, code)
        self.assertEqual("AUTH_EXPIRED", lines[-1]["result"])

    def test_invalid_json_retries_then_succeeds(self):
        html = FakeResponse(None, status_code=200, text="<html>maintenance</html>")
        factory = factory_for([
            html,                                                         # sign_status 首次非 JSON
            FakeResponse({"is_sign_in": True}),                           # 重试成功
            FakeResponse({}),                                             # unclaimed
            FakeResponse({"access_token": "newacc", "refresh_token": "newref"}),
        ])
        with unittest.mock.patch.object(atomgit_grow.time, "sleep"):
            lines = []
            code = atomgit_grow.run(env={"ATOMGIT_COOKIE": COOKIE}, session_factory=factory, output=lines.append)
        self.assertEqual(0, code)
        self.assertEqual("OK", lines[-1]["result"])
        self.assertEqual(4, len(factory.sessions[0].calls))

    def test_invalid_json_failure_still_refreshes_cookie(self):
        responses = [FakeResponse(None, status_code=200, text="<html>busy</html>")
                     for _ in range(atomgit_grow.REQUEST_RETRIES)]
        responses.append(FakeResponse({"access_token": "newacc", "refresh_token": "newref"}))
        factory = factory_for(responses)
        with unittest.mock.patch.object(atomgit_grow.time, "sleep"):
            lines = []
            code = atomgit_grow.run(env={"ATOMGIT_COOKIE": COOKIE}, session_factory=factory, output=lines.append)
        self.assertEqual(1, code)
        last = lines[-1]
        self.assertEqual("INVALID_JSON", last["result"])
        self.assertIn("content-type", last["message"])
        self.assertTrue(last["refreshed"])
        self.assertIn("GITCODE_ACCESS_TOKEN=newacc", last["new_cookie"])

    def test_refresh_replaces_both_tokens_in_cookie(self):
        # 给 refresh_token 提供有效的续期响应，验证新 token 替换进 cookie
        session = FakeSession([FakeResponse({"access_token": "newacc", "refresh_token": "newref"})])
        new_cookie, err = atomgit_grow.refresh_token(session, COOKIE, "https://example.test")
        self.assertIsNone(err)
        self.assertIn("GITCODE_ACCESS_TOKEN=newacc", new_cookie)
        self.assertIn("GITCODE_REFRESH_TOKEN=newref", new_cookie)
        self.assertIn("GitCodeUserName=adgykun", new_cookie)
        self.assertNotIn("acc123", new_cookie)
        self.assertNotIn("ref456", new_cookie)


if __name__ == "__main__":
    unittest.main()