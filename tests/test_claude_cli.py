import json
import os
import subprocess
import unittest
from unittest import mock

import claude_cli


class AskTests(unittest.TestCase):
    def _run(self, out=None, code=0, err="", exc=None, which="C:/bin/claude.exe", **kw):
        def fake_run(cmd, **k):
            self.cmd, self.kw = cmd, k
            if exc:
                raise exc
            return subprocess.CompletedProcess([], code, stdout=json.dumps(out) if out is not None else "", stderr=err)
        with mock.patch.object(claude_cli.shutil, "which", return_value=which), mock.patch.object(claude_cli.subprocess, "run", fake_run), \
                mock.patch.object(claude_cli, "load_env"):
            return claude_cli.ask("system text", "user text", **kw)

    GOOD = {"is_error": False, "result": '{"a": 1}', "total_cost_usd": 0.01, "structured_output": {"a": 1},
            "usage": {"input_tokens": 2, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 10, "output_tokens": 5}}

    def test_reply_carries_text_data_tokens_and_cost(self):
        r = self._run(self.GOOD, schema={"type": "object"})
        self.assertEqual((r.text, r.data, r.tokens, r.cost), ('{"a": 1}', {"a": 1}, 117, 0.01))
        self.assertIn("--json-schema", self.cmd)

    def test_no_schema_means_no_schema_flag(self):
        self._run(self.GOOD)
        self.assertNotIn("--json-schema", self.cmd)

    def test_the_call_is_sandboxed(self):
        self._run(self.GOOD)
        for flag in ("-p", "--no-session-persistence", "--disable-slash-commands", "--strict-mcp-config"):
            self.assertIn(flag, self.cmd)
        self.assertEqual(self.cmd[self.cmd.index("--tools") + 1], "")            # no tools at all
        self.assertEqual(self.cmd[self.cmd.index("--setting-sources") + 1], "")  # no user/project settings
        self.assertEqual(self.cmd[self.cmd.index("--system-prompt") + 1], "system text")
        self.assertEqual(self.kw["input"], "user text")                          # the prompt goes through stdin
        self.assertNotEqual(self.kw["cwd"], os.getcwd())                         # an empty temp folder, not the project

    def test_model_comes_from_argument_then_environment_then_default(self):
        with mock.patch.dict(os.environ, {"CLAUDE_MODEL": "opus"}):
            self._run(self.GOOD)
            self.assertEqual(self.cmd[self.cmd.index("--model") + 1], "opus")
            self._run(self.GOOD, model="haiku")
            self.assertEqual(self.cmd[self.cmd.index("--model") + 1], "haiku")
        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop("CLAUDE_MODEL", None)
            self._run(self.GOOD)
            self.assertEqual(self.cmd[self.cmd.index("--model") + 1], "sonnet")

    def test_problems_become_messages(self):
        with self.assertRaisesRegex(claude_cli.ClaudeUnavailable, "wasn't found"):
            self._run(which=None)
        with self.assertRaisesRegex(claude_cli.ClaudeUnavailable, "sign in"):
            self._run({"is_error": True, "result": "Not logged in"}, code=1)
        with self.assertRaises(claude_cli.ClaudeUnavailable):
            self._run(None, code=1, err="boom")

    def test_a_slow_call_is_a_timeout_not_a_dead_claude(self):
        with self.assertRaises(claude_cli.ClaudeTimeout) as cm:
            self._run(exc=subprocess.TimeoutExpired("claude", 1))
        self.assertIsInstance(cm.exception, claude_cli.ClaudeUnavailable)


if __name__ == "__main__":
    unittest.main()
