import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import history
from pools import PoolSnapshot
from usage import RateWindow, UsageSnapshot


class TestHistory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old = (history.DATA_DIR, history.HISTORY_FILE, history.SETTINGS_FILE)
        history.DATA_DIR = Path(self.tmp.name)
        history.HISTORY_FILE = history.DATA_DIR / "history.jsonl"
        history.SETTINGS_FILE = history.DATA_DIR / "settings.json"

    def tearDown(self):
        self.tmp.cleanup()
        history.DATA_DIR, history.HISTORY_FILE, history.SETTINGS_FILE = self._old

    def test_append_and_load_roundtrip(self):
        snap = UsageSnapshot(
            fetched_at=datetime.now().timestamp(),
            weekly=RateWindow(62.0, 10080, 1790000000),
        )
        history.append_sample(snap)
        samples = history.load_samples()
        self.assertEqual(len(samples), 1)
        self.assertAlmostEqual(samples[0][1], 62.0)

    def test_append_without_weekly_is_noop(self):
        history.append_sample(UsageSnapshot(fetched_at=0.0, error="x"))
        self.assertEqual(history.load_samples(), [])

    def test_corrupt_lines_skipped(self):
        history.DATA_DIR.mkdir(parents=True, exist_ok=True)
        history.HISTORY_FILE.write_text("not json\n{\"ts\": 1, \"used\": \"x\"}\n", encoding="utf-8")
        self.assertEqual(history.load_samples(), [])

    def test_settings_roundtrip(self):
        history.save_settings({"pos": [100, 200]})
        self.assertEqual(history.load_settings(), {"pos": [100, 200]})

    def test_legacy_rows_without_pool_read_as_codex(self):
        now = datetime.now().timestamp()
        history.DATA_DIR.mkdir(parents=True, exist_ok=True)
        row = {"ts": now, "used": 41.5, "resets_at": 1790000000, "win_min": 10080}
        history.HISTORY_FILE.write_text(json.dumps(row) + "\n", encoding="utf-8")
        self.assertEqual(len(history.load_samples()), 1)
        self.assertEqual(len(history.load_samples(pool="codex")), 1)
        self.assertAlmostEqual(history.load_samples(pool="codex")[0][1], 41.5)
        self.assertEqual(history.load_samples(pool="gemini"), [])

    def test_multi_pool_isolation(self):
        now = datetime.now().timestamp()
        history.append_sample(UsageSnapshot(
            fetched_at=now - 10,
            weekly=RateWindow(20.0, 10080, 1790000000),
        ))
        history.append_sample(PoolSnapshot(
            pool_id="gemini",
            label="Gemini",
            fetched_at=now - 5,
            weekly=RateWindow(5.0, 10080, 1790000100),
        ))
        history.append_sample(PoolSnapshot(
            pool_id="claude",
            label="Claude Opus",
            fetched_at=now,
            weekly=RateWindow(49.0, 10080, 1790000200),
        ))
        codex_s = history.load_samples(pool="codex")
        gemini_s = history.load_samples(pool="gemini")
        claude_s = history.load_samples(pool="claude")
        self.assertEqual([round(u) for _, u in codex_s], [20])
        self.assertEqual([round(u) for _, u in gemini_s], [5])
        self.assertEqual([round(u) for _, u in claude_s], [49])

    def test_load_raw_samples_includes_resets_at(self):
        now = datetime.now().timestamp()
        history.append_sample(PoolSnapshot(
            pool_id="claude",
            label="Claude Opus",
            fetched_at=now - 10,
            weekly=RateWindow(48.0, 10080, 1790000200),
        ))
        history.append_sample(PoolSnapshot(
            pool_id="claude",
            label="Claude Opus",
            fetched_at=now - 20,
            weekly=RateWindow(45.0, 10080, 1790000200),
        ))
        history.append_sample(PoolSnapshot(
            pool_id="claude",
            label="Claude Opus",
            fetched_at=now - 5,
            weekly=RateWindow(50.0, 10080, None),
        ))
        history.append_sample(PoolSnapshot(
            pool_id="gemini",
            label="Gemini",
            fetched_at=now - 15,
            weekly=RateWindow(3.0, 10080, 1790000100),
        ))
        raw = history.load_raw_samples(days=30.0, pool="claude")
        self.assertEqual(len(raw), 2)
        self.assertEqual(raw[0], (now - 20, 45.0, 1790000200))
        self.assertEqual(raw[1], (now - 10, 48.0, 1790000200))

    def test_load_multi_pool_trend_converts_to_remaining_and_downsamples(self):
        now = datetime.now().timestamp()
        for i in range(60):
            history.append_sample(PoolSnapshot(
                pool_id="gemini",
                label="Gemini",
                fetched_at=now - (60 - i) * 60,
                weekly=RateWindow(10.0 + i * 0.5, 10080, 1790000100),
            ))
        history.append_sample(UsageSnapshot(
            fetched_at=now - 30,
            weekly=RateWindow(5.0, 10080, 1790000000),
        ))
        trend = history.load_multi_pool_trend(days=7.0, max_points=20)
        self.assertLessEqual(len(trend["gemini"]), 20)
        self.assertAlmostEqual(trend["gemini"][0][1], 90.0)
        self.assertAlmostEqual(trend["gemini"][-1][1], 90.0 - 59 * 0.5)
        self.assertAlmostEqual(trend["codex"][-1][1], 95.0)
        self.assertEqual(trend["claude"], [])


if __name__ == "__main__":
    unittest.main()
