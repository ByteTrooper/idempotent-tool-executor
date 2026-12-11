import contextlib
import io
import json
import unittest

from idempotent_tool_executor.cli import main
from idempotent_tool_executor.demo import concurrent_duplicates, flaky_tool


def run_cli(argv):
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


class DuplicateDemoTests(unittest.TestCase):
    def test_tool_runs_once(self):
        report = concurrent_duplicates(calls=6, delay_ms=20)
        self.assertEqual(report["tool_executions"], 1)
        self.assertEqual(report["responses"], 6)
        self.assertEqual(report["distinct_charged_amounts"], 1)
        self.assertEqual(report["stats"]["executions"], 1)

    def test_single_call(self):
        report = concurrent_duplicates(calls=1, delay_ms=0)
        self.assertEqual(report["tool_executions"], 1)
        self.assertEqual(report["stats"]["cache_hits"], 0)

    def test_invalid_args(self):
        with self.assertRaises(ValueError):
            concurrent_duplicates(calls=0)
        with self.assertRaises(ValueError):
            concurrent_duplicates(delay_ms=-1)


class FlakyDemoTests(unittest.TestCase):
    def test_retries_recover(self):
        report = flaky_tool(retries=2, fail_times=2)
        self.assertTrue(report["ok"])
        self.assertEqual(report["tool_calls"], 3)
        self.assertEqual(report["stats"]["retries"], 2)

    def test_not_enough_retries(self):
        report = flaky_tool(retries=0, fail_times=2)
        self.assertFalse(report["ok"])
        self.assertIn("ToolFailedError", report["error"])

    def test_never_fails(self):
        report = flaky_tool(retries=1, fail_times=0)
        self.assertTrue(report["ok"])
        self.assertEqual(report["tool_calls"], 1)
        self.assertEqual(report["stats"]["retries"], 0)

    def test_invalid_args(self):
        with self.assertRaises(ValueError):
            flaky_tool(retries=-1)
        with self.assertRaises(ValueError):
            flaky_tool(fail_times=-1)


class CliTests(unittest.TestCase):
    def test_duplicates_text(self):
        code, out, _ = run_cli(["duplicates", "--calls", "5", "--delay-ms", "10"])
        self.assertEqual(code, 0)
        self.assertIn("calls: 5", out)
        self.assertIn("tool executions: 1", out)
        self.assertIn("single_flight_waits=", out)

    def test_duplicates_json(self):
        code, out, _ = run_cli(["duplicates", "--calls", "4", "--json"])
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["calls"], 4)
        self.assertEqual(report["tool_executions"], 1)

    def test_flaky_text(self):
        code, out, _ = run_cli(["flaky", "--retries", "2", "--fail-times", "2"])
        self.assertEqual(code, 0)
        self.assertIn("ok: True", out)
        self.assertIn("retries: 2", out)

    def test_flaky_json(self):
        code, out, _ = run_cli(["flaky", "--json"])
        self.assertEqual(code, 0)
        self.assertIn("stats", json.loads(out))

    def test_bad_calls_fails(self):
        code, _, err = run_cli(["duplicates", "--calls", "0"])
        self.assertEqual(code, 2)
        self.assertTrue(err)


if __name__ == "__main__":
    unittest.main()
