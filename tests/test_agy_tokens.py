import json
import tempfile
import unittest
from pathlib import Path

from agy_tokens import (
    agy_calibration,
    agy_inference_stats,
    agy_window_usage,
    classify_agy_model,
    parse_transcript,
    refresh_agy_tokens,
)


def _line(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False)


class TestClassifyAgyModel(unittest.TestCase):
    def test_model_groups(self):
        self.assertEqual(classify_agy_model("gemini-4-carbon-high"), "gemini")
        self.assertEqual(classify_agy_model("orchestrator-neon"), "gemini")
        self.assertEqual(classify_agy_model("claude-opus-5-5-high"), "claude")
        self.assertEqual(classify_agy_model("claude-sonnet-5-5"), "claude")
        self.assertEqual(classify_agy_model("gpt-5.4"), "claude")
        self.assertEqual(classify_agy_model("o3"), "claude")
        self.assertIsNone(classify_agy_model("unknown-x"))
        self.assertIsNone(classify_agy_model(None))


class TestParseTranscript(unittest.TestCase):
    def test_non_cached_and_cached_and_timing_filters(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "transcript.jsonl"
            f.write_text("\n".join([
                "corrupt line {",
                # 1) DONE + tool_calls + next GENERIC -> counts tokens & speed (10s, 1000 out -> 100 tok/s)
                _line({
                    "type": "PLANNER_RESPONSE", "status": "DONE",
                    "created_at": "2026-12-26T10:00:00Z",
                    "model": "claude-opus-5-5-high",
                    "input_tokens": 500, "cache_read_tokens": 100000, "output_tokens": 1000,
                    "tool_calls": [{"name": "read_file"}],
                }),
                _line({"type": "GENERIC", "created_at": "2026-12-26T10:00:10Z"}),
                # 2) Next is USER_INPUT -> counts tokens (at start_ts), NOT speed!
                _line({
                    "type": "PLANNER_RESPONSE", "status": "DONE",
                    "created_at": "2026-12-26T10:01:00Z",
                    "model": "claude-opus-5-5-high",
                    "input_tokens": 200, "cache_read_tokens": 50000, "output_tokens": 400,
                }),
                _line({"type": "USER_INPUT", "created_at": "2026-12-26T10:05:00Z"}),
                # 3) Next is SYSTEM_MESSAGE -> counts tokens, NOT speed!
                _line({
                    "type": "PLANNER_RESPONSE", "status": "DONE",
                    "created_at": "2026-12-26T10:06:00Z",
                    "model": "gemini-4-carbon-high",
                    "input_tokens": 300, "cache_read_tokens": 20000, "output_tokens": 600,
                    "tool_calls": [{"name": "run_command"}],
                }),
                _line({"type": "SYSTEM_MESSAGE", "created_at": "2026-12-26T10:06:30Z"}),
                # 4) CANCELED -> ignored for speed (still counted for tokens if present? skip CANCELED speed)
                _line({
                    "type": "PLANNER_RESPONSE", "status": "CANCELED",
                    "created_at": "2026-12-26T10:07:00Z",
                    "model": "gemini-4-helium-high",
                    "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 150,
                    "tool_calls": [{"name": "read_file"}],
                }),
                _line({"type": "GENERIC", "created_at": "2026-12-26T10:07:05Z"}),
            ]), encoding="utf-8")
            tr = parse_transcript(f, conv_id="conv-1")
            self.assertIsNotNone(tr)
            # input_tokens is already non-cached, do not subtract cache_read_tokens
            in_c, cache_c, out_c = agy_window_usage([tr], "claude", 0.0)
            self.assertEqual((in_c, cache_c, out_c), (700, 150000, 1400))
            in_g, cache_g, out_g = agy_window_usage([tr], "gemini", 0.0)
            self.assertEqual((in_g, cache_g, out_g), (300, 20000, 750))
            # Only step 1 qualifies for speed_recs
            self.assertEqual(len(tr.speed_recs), 1)
            _, pool_id, model, out_t, secs = tr.speed_recs[0]
            self.assertEqual((pool_id, model, out_t), ("claude", "claude-opus-5-5-high", 1000))
            self.assertAlmostEqual(secs, 10.0)

    def test_refresh_agy_tokens_scans_brain_dir(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_path = root / "abc-123" / ".system_generated" / "logs" / "transcript.jsonl"
            log_path.parent.mkdir(parents=True)
            log_path.write_text(_line({
                "type": "PLANNER_RESPONSE", "status": "DONE",
                "created_at": "2026-12-26T10:00:00Z",
                "model": "gemini-4-carbon-high",
                "input_tokens": 100, "cache_read_tokens": 900, "output_tokens": 200,
            }), encoding="utf-8")
            trs = refresh_agy_tokens(root)
            self.assertEqual(len(trs), 1)
            self.assertEqual(trs[0].conv_id, "abc-123")


class TestAgyInferenceAndCalibration(unittest.TestCase):
    def test_prefers_latest_active_model_over_higher_earlier_volume(self):
        from agy_tokens import TranscriptTokens
        now = 1_800_000_000.0
        tr = TranscriptTokens(
            conv_id="c1",
            end_ts=now,
            steps=[
                (now - 1200, "gemini", "gemini-4-helium-high", 1000, 5000, 4000),
                (now - 30, "gemini", "gemini-4-carbon-medium", 1000, 5000, 600),
            ],
            speed_recs=[
                (now - 1200, "gemini", "gemini-4-helium-high", 4000, 15.0),   # 266.7 tok/s, larger volume but older
                (now - 30, "gemini", "gemini-4-carbon-medium", 600, 7.5),     # 80.0 tok/s, latest active model
            ],
        )
        stats = agy_inference_stats([tr], "gemini", window_min=60.0, now=now)
        self.assertEqual(stats["model"], "Carbon")
        self.assertAlmostEqual(stats["rate"], 80.0)
        self.assertEqual(stats["convs"], 1)

    def test_stepped_series_from_fractional_start(self):
        from agy_tokens import TranscriptTokens
        resets = 1_800_500_000
        tr = TranscriptTokens(
            conv_id="c1",
            end_ts=120.0,
            steps=[
                (105.0, "gemini", "gemini-4-carbon-high", 400_000, 3_600_000, 0),
                (115.0, "gemini", "gemini-4-carbon-high", 300_000, 2_700_000, 0),
            ],
            speed_recs=[],
        )
        # Starts at 5.8%, crosses 6.8% and 7.9% (+2.1% total, only 1 integer bucket [6,7])
        raw_history = [
            (100.0, 5.8, resets),
            (110.0, 6.8, resets),
            (120.0, 7.9, resets),
        ]
        cal = agy_calibration([tr], "gemini", raw_history)
        self.assertGreaterEqual(len(cal["eq_series"]), 2)

    def test_fallback_to_24h_when_recent_window_empty(self):
        from agy_tokens import TranscriptTokens
        now = 1_800_000_000.0
        tr = TranscriptTokens(
            conv_id="c1",
            end_ts=now - 7200,
            steps=[],
            speed_recs=[(now - 7200, "claude", "claude-opus-5-5-high", 1200, 20.0)],
        )
        stats = agy_inference_stats([tr], "claude", window_min=60.0, fallback_min=24 * 60.0, now=now)
        self.assertEqual(stats["model"], "Opus 5.5")
        self.assertAlmostEqual(stats["rate"], 60.0)

    def test_calibration_aligns_polls_and_steps(self):
        from agy_tokens import TranscriptTokens
        resets = 1_800_500_000
        tr = TranscriptTokens(
            conv_id="c1",
            end_ts=130.0,
            steps=[
                (105.0, "claude", "claude-opus-5-5-high", 100_000, 900_000, 50_000),   # 150k net (100 -> 110)
                (115.0, "claude", "claude-opus-5-5-high", 200_000, 1_800_000, 100_000), # 300k net (110 -> 120)
                (125.0, "claude", "claude-opus-5-5-high", 100_000, 900_000, 50_000),   # 150k net (120 -> 130)
                (125.0, "gemini", "gemini-4-carbon-high", 999_999, 0, 0),               # other pool ignored
            ],
            speed_recs=[],
        )
        raw_history = [
            (100.0, 10.0, resets),
            (110.0, 11.0, resets),  # +150k net for +1%
            (120.0, 12.0, resets),  # +300k net for +1%
            (130.0, 13.0, resets),  # +150k net for +1%
        ]
        cal = agy_calibration([tr], "claude", raw_history)
        self.assertAlmostEqual(cal["per_pct_last"], 150_000, delta=1)
        self.assertAlmostEqual(cal["per_pct_med"], 150_000, delta=1)
        self.assertEqual(len(cal["eq_series"]), 3)
        self.assertEqual([round(x["v"]) for x in cal["eq_series"]], [150_000, 300_000, 150_000])

    def test_calibration_under_one_percent_reports_calibrating(self):
        from agy_tokens import TranscriptTokens
        resets = 1_800_500_000
        tr = TranscriptTokens(
            conv_id="c1",
            end_ts=110.0,
            steps=[(105.0, "gemini", "gemini-4-carbon-high", 50_000, 450_000, 10_000)],
            speed_recs=[],
        )
        raw_history = [(100.0, 4.0, resets), (110.0, 4.5, resets)]
        cal = agy_calibration([tr], "gemini", raw_history)
        self.assertIsNone(cal["per_pct_last"])
        self.assertIsNone(cal["per_pct_med"])
        self.assertEqual(cal["calibrating_tokens"], 60_000)


if __name__ == "__main__":
    unittest.main()
