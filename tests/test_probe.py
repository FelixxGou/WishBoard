"""Headless session safety tests with no editor or project writes."""

from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "eda-hardware-design" / "scripts"))
import probe


class SessionTests(unittest.TestCase):
    def setUp(self):
        cli = patch.object(probe, "run_cli")
        delay = patch.object(probe.time, "sleep")
        self.cli = cli.start()
        self.addCleanup(cli.stop)
        delay.start()
        self.addCleanup(delay.stop)
        self.first = {"sessionId": "one"}
        self.second = {"sessionId": "two"}

    def write(self, *responses):
        self.cli.side_effect = responses
        return probe.invoke_headless("eda", Path("write.js"), {"projectId": "target", "write": True},
                                     120, "sample.eprj3")

    def commands(self):
        return [call.args[1] for call in self.cli.call_args_list]

    def test_retry_only_after_closed_readiness_timeout(self):
        result = self.write(self.first, probe.CliTimeout("REQUEST_TIMEOUT"), None,
                            self.second, "target", {"saved": True}, None)
        self.assertEqual(result, {"saved": True})
        commands = self.commands()
        self.assertEqual([c[0] for c in commands],
                         ["open", "invoke", "session", "open", "invoke", "invoke", "session"])
        self.assertEqual(commands[2], ["session", "close", "--session", "one", "--destroy"])
        self.assertEqual([c[2] for c in commands if "--code-file" in c], ["two"])
        self.assertEqual(commands[1][-1], "35000")
        self.assertEqual(commands[5][-1], "125000")

    def test_two_unready_sessions_stop_before_write(self):
        with self.assertRaisesRegex(probe.ProbeError, "Write not sent"):
            self.write(self.first, None, None, self.second, None, None)
        self.assertFalse(any("--code-file" in c for c in self.commands()))
        self.assertEqual(self.commands()[-1][-2:], ["two", "--destroy"])

    def test_close_failure_prevents_reopen(self):
        with self.assertRaisesRegex(probe.ProbeError, "readiness.*Could not close"):
            self.write(self.first, probe.CliTimeout("timeout"), probe.ProbeError("busy"))
        self.assertEqual(len(self.commands()), 3)

    def test_wrong_target_no_retry(self):
        with self.assertRaisesRegex(probe.ProbeError, "Unexpected readiness"):
            self.write(self.first, "other", None)
        self.assertEqual(len(self.commands()), 3)

    def test_write_timeout_never_replayed(self):
        with self.assertRaisesRegex(probe.ProbeError, "Outcome unknown.*do not replay"):
            self.write(self.first, "target", probe.CliTimeout("timeout"), None)
        self.assertEqual([c[0] for c in self.commands()], ["open", "invoke", "invoke", "session"])

    def test_open_timeout_has_no_session_to_retry(self):
        with self.assertRaises(probe.CliTimeout):
            self.write(probe.CliTimeout("open timeout"))
        self.assertEqual(len(self.commands()), 1)

    def test_init_uses_local_uuid_and_ceiling(self):
        self.cli.side_effect = [self.first, "target", {"ids": ["page"]}, None]
        probe.invoke_headless("eda", "init", {"localUuid": "target", "write": True}, 8, "sample.eprj3")
        commands = self.commands()
        self.assertIn(probe.READY_CODE, commands[1])
        self.assertEqual(commands[1][-1], "13000")
        self.assertIn("init", commands[2])

    def test_read_only_does_not_send_preflight(self):
        self.cli.side_effect = [self.first, {"ok": True}, None]
        probe.invoke_headless("eda", "read", {"write": False}, 1, "sample.eprj3")
        self.assertEqual(len(self.commands()), 3)


class TimeoutTests(unittest.TestCase):
    def test_structured_and_process_timeout(self):
        def failed(*args, **kwargs):
            kwargs["stdout"].write(b'{"ok":false,"error":{"code":"REQUEST_TIMEOUT"}}')
            return subprocess.CompletedProcess(args, 1)

        for error in (failed, subprocess.TimeoutExpired("eda", 1)):
            with patch.object(subprocess, "run", side_effect=error), self.assertRaises(probe.CliTimeout):
                probe.run_cli("eda", ["invoke"], 1)
