import os
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import atomcode_daily as ac


class AtomCodeDailyTests(unittest.TestCase):
    def test_binary_version_parses_output(self):
        with patch.object(ac.subprocess, "run", return_value=SimpleNamespace(stdout="atomcode 5.3.0 (unknown)\n")):
            self.assertEqual(ac.binary_version("/tmp/atomcode"), "5.3.0")
        self.assertIsNone(ac.binary_version(None))

    def test_install_binary_pins_version_and_verifies_digest(self):
        env = dict(os.environ, ATOMCODE_ALLOW_UNVERIFIED="")
        with patch.dict(os.environ, env, clear=False), \
             patch.object(ac, "binary_version", side_effect=[None, ac.PINNED_VERSION.lstrip("v")]), \
             patch.object(ac, "sha256_file", return_value=ac.PINNED_SHA256[ac.platform_key()]), \
             patch.object(ac.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")) as run:
            ac.install_binary()
        kwargs = run.call_args.kwargs
        self.assertEqual(kwargs["env"]["ATOMCODE_VERSION"], ac.PINNED_VERSION)
        self.assertEqual(kwargs["env"]["ATOMCODE_ALLOW_UNVERIFIED"], "1")

    def test_install_binary_rejects_digest_mismatch(self):
        env = dict(os.environ, ATOMCODE_ALLOW_UNVERIFIED="1")
        with patch.dict(os.environ, env, clear=False), \
             patch.object(ac, "binary_version", side_effect=[None, ac.PINNED_VERSION.lstrip("v")]), \
             patch.object(ac, "sha256_file", return_value="0" * 64), \
             patch.object(ac.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")):
            with self.assertRaises(RuntimeError):
                ac.install_binary()

    def test_install_binary_skips_when_version_matches(self):
        with patch.object(ac, "binary_version", return_value=ac.PINNED_VERSION.lstrip("v")), \
             patch.object(ac, "sha256_file", return_value=ac.PINNED_SHA256[ac.platform_key()]), \
             patch.object(ac.subprocess, "run") as run:
            ac.install_binary()
        run.assert_not_called()

    def test_chat_retries_transient_failure(self):
        results = [
            SimpleNamespace(returncode=1, stdout="", stderr="transient error"),
            SimpleNamespace(returncode=0, stdout="ok\n", stderr=""),
        ]
        with patch.object(ac.subprocess, "run", side_effect=results), \
             patch.object(ac.time, "sleep"):
            out = ac.chat("/tmp/atomcode", "hi", attempts=3)
        self.assertEqual(out["rc"], 0)
        self.assertEqual(out["reply"], "ok")
        self.assertEqual(out["attempts"], 2)
        self.assertEqual(len(out["errors"]), 1)

    def test_chat_records_stderr_when_all_attempts_fail(self):
        res = SimpleNamespace(returncode=1, stdout="", stderr="builder error: relative URL without a base")
        with patch.object(ac.subprocess, "run", return_value=res), \
             patch.object(ac.time, "sleep"):
            out = ac.chat("/tmp/atomcode", "hi", attempts=3)
        self.assertEqual(out["rc"], 1)
        self.assertEqual(out["attempts"], 3)
        self.assertIn("relative URL without a base", out["stderr"])
        self.assertEqual(len(out["errors"]), 3)


if __name__ == "__main__":
    unittest.main()
