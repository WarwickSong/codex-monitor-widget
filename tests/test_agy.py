import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from agy import AgyError, fetch_agy, find_agy, parse_agy_usage

FIXTURE = Path(__file__).parent / "fixtures" / "agy_usage_2026-12-26.json"


def load_fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def epoch(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())


class TestParseAgyUsage(unittest.TestCase):
    def test_real_sample_gemini_weekly(self):
        pools = parse_agy_usage(load_fixture())
        w = pools["gemini"].weekly
        self.assertAlmostEqual(w.used_pct, 3.04, places=2)
        self.assertEqual(w.window_minutes, 7 * 24 * 60)
        self.assertEqual(w.resets_at, epoch("2027-01-02T08:57:17Z"))

    def test_real_sample_claude_five_hour(self):
        pools = parse_agy_usage(load_fixture())
        h = pools["claude"].five_hour
        self.assertAlmostEqual(h.used_pct, 80.87, places=2)
        self.assertEqual(h.window_minutes, 300)
        self.assertEqual(h.resets_at, epoch("2026-12-26T13:48:16Z"))

    def test_pool_labels(self):
        pools = parse_agy_usage(load_fixture())
        self.assertEqual(pools["gemini"].label, "Gemini")
        self.assertEqual(pools["claude"].label, "Claude Opus")
        self.assertIsNone(pools["claude"].error)

    def test_failed_status_raises(self):
        with self.assertRaises(AgyError):
            parse_agy_usage({"status": "ERROR", "response": "not signed in"})

    def test_unknown_group_kept_with_group_name(self):
        payload = {"status": "SUCCESS", "command": {"data": {"groups": [
            {"name": "Future Models", "buckets": [
                {"id": "future-weekly", "window": "weekly", "remaining_fraction": 0.5,
                 "reset_time": "2027-01-02T00:00:00Z"}]}]}}}
        pools = parse_agy_usage(payload)
        self.assertEqual(pools["future"].label, "Future Models")
        self.assertAlmostEqual(pools["future"].weekly.used_pct, 50.0)
        self.assertIsNone(pools["future"].five_hour)

    def test_bucket_without_fraction_is_skipped(self):
        payload = {"status": "SUCCESS", "command": {"data": {"groups": [
            {"name": "Gemini Models", "buckets": [
                {"id": "gemini-5h", "window": "5h", "reset_time": "2027-01-02T00:00:00Z"}]}]}}}
        pools = parse_agy_usage(payload)
        self.assertIsNone(pools["gemini"].five_hour)


def fake_runner(stdout="", returncode=0, stderr="", exc=None):
    def run(*args, **kwargs):
        if exc is not None:
            raise exc
        return subprocess.CompletedProcess(args[0], returncode, stdout, stderr)
    return run


class TestFetchAgy(unittest.TestCase):
    def test_success_returns_both_pools(self):
        pools = fetch_agy(exe="agy", runner=fake_runner(FIXTURE.read_text(encoding="utf-8")))
        self.assertEqual(set(pools), {"gemini", "claude"})

    def test_missing_executable(self):
        with self.assertRaises(AgyError) as ctx:
            fetch_agy(exe=None, runner=fake_runner())
        self.assertIn("未安装", str(ctx.exception))

    def test_nonzero_exit_reports_stderr(self):
        with self.assertRaises(AgyError) as ctx:
            fetch_agy(exe="agy", runner=fake_runner(returncode=1, stderr="Please run agy login\n"))
        self.assertIn("agy login", str(ctx.exception))

    def test_timeout(self):
        exc = subprocess.TimeoutExpired(cmd="agy", timeout=20)
        with self.assertRaises(AgyError) as ctx:
            fetch_agy(exe="agy", runner=fake_runner(exc=exc))
        self.assertIn("超时", str(ctx.exception))

    def test_invalid_json(self):
        with self.assertRaises(AgyError):
            fetch_agy(exe="agy", runner=fake_runner(stdout="not json"))


class TestFindAgy(unittest.TestCase):
    def test_prefers_path(self):
        self.assertEqual(find_agy(which=lambda _: r"C:\bin\agy.exe", localappdata=None), r"C:\bin\agy.exe")

    def test_falls_back_to_localappdata(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "agy" / "bin" / "agy.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"")
            self.assertEqual(find_agy(which=lambda _: None, localappdata=tmp), str(exe))

    def test_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(find_agy(which=lambda _: None, localappdata=tmp))


if __name__ == "__main__":
    unittest.main()
