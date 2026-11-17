import tempfile
import unittest
from pathlib import Path

from tokens import (
    SessionTokens, cache_hit_rate, fit_tokens_per_pct, fmt_tok,
    inference_stats, refresh, session_totals, window_usage,
)


def _count_evt(ts, inp, cached, out, pct, resets, cache_write=0):
    return (
        '{"timestamp":"%s","type":"event_msg","payload":{"type":"token_count",'
        '"info":{"total_token_usage":{"input_tokens":%d,"cached_input_tokens":%d,'
        '"cache_write_input_tokens":%d,"output_tokens":%d,"total_tokens":%d}},'
        '"rate_limits":{"primary":{"used_percent":%s,"window_minutes":10080,'
        '"resets_at":%d}}}}'
        % (ts, inp, cached, cache_write, out, inp + out, pct, resets)
    )


class TestSessionTotals(unittest.TestCase):
    def test_parse_last_event(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "rollout-2026-10-30T10-00-00-01a1-1.jsonl"
            f.write_text("\n".join([
                '{"timestamp":"2026-10-30T02:00:41Z","type":"other"}',
                _count_evt("2026-10-30T02:00:41Z", 100, 0, 10, "1.0", 1000),
                _count_evt("2026-10-30T03:00:41Z", 200, 50, 20, "2.5", 1000),
            ]), encoding="utf-8")
            s = session_totals(f)
            self.assertEqual((s.input_t, s.cached_t, s.output_t), (150, 50, 20))
            self.assertEqual(s.pct_end, 2.5)
            self.assertEqual(s.resets_at, 1000)
            self.assertEqual(s.total, 220)

    def test_no_token_events(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "rollout-x.jsonl"
            f.write_text('{"timestamp":"2026-10-30T02:00:41Z","type":"other"}',
                         encoding="utf-8")
            self.assertIsNone(session_totals(f))

    def test_parse_throughput_events(self):
        """逐次输出与 Reasoning/AgentMessage 生成时长被保留。"""
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "rollout-2026-10-30T10-00-00-01a1-1.jsonl"
            f.write_text("\n".join([
                '{"timestamp":"2026-10-30T02:00:00Z","type":"session_meta",'
                '"payload":{"id":"child","parent_thread_id":"root"}}',
                _count_evt("2026-10-30T02:00:41Z", 100, 0, 10, "1.0", 1000),
                '{"timestamp":"2026-10-30T02:00:42Z","type":"token_usage_record",'
                '"payload":{"thread_id":"child","turn_id":"t1",'
                '"usage":{"output_tokens":120}}}',
                '{"timestamp":"2026-10-30T02:00:45Z","type":"event_msg",'
                '"payload":{"type":"item_completed","turn_id":"t1",'
                '"item":{"type":"Reasoning"},"started_at_ms":1000,"completed_at_ms":3000}}',
                '{"timestamp":"2026-10-30T02:00:46Z","type":"event_msg",'
                '"payload":{"type":"item_completed","turn_id":"t1",'
                '"item":{"type":"CommandExecution"},"started_at_ms":3000,"completed_at_ms":9000}}',
                '{"timestamp":"2026-10-30T02:00:47Z","type":"event_msg",'
                '"payload":{"type":"token_count","info":{'
                '"total_token_usage":{"input_tokens":300,"cached_input_tokens":200,'
                '"cache_write_input_tokens":0,"output_tokens":40,"total_tokens":340},'
                '"last_token_usage":{"input_tokens":120,"cached_input_tokens":80,'
                '"cache_write_input_tokens":0,"output_tokens":30,'
                '"reasoning_output_tokens":20,"total_tokens":150}},'
                '"rate_limits":{"primary":{"used_percent":1.5,'
                '"window_minutes":10080,"resets_at":1000}}}}',
            ]), encoding="utf-8")
            s = session_totals(f, since_ts=0)
            self.assertEqual((s.thread_id, s.parent_id), ("child", "root"))
            self.assertEqual(s.token_recs, [(s.token_recs[0][0], "t1", 120)])
            self.assertEqual(len(s.model_items), 1)
            self.assertAlmostEqual(s.model_items[0][2], 2.0)
            # output_tokens 已含 reasoning_output_tokens
            self.assertEqual(len(s.count_samples), 1)
            ts, pct, resets, inp, cached, out = s.count_samples[0]
            self.assertEqual((pct, resets, inp, cached, out), (1.5, 1000, 120, 80, 30))

    def test_inference_stats_groups_subagents_and_averages(self):
        now = 100_000.0
        root = SessionTokens(
            end_ts=now, resets_at=None, pct_end=None, thread_id="root",
            token_recs=[(now - 600, "t1", 900)],
            model_items=[(now - 600, "t1", 30.0)],
        )
        child = SessionTokens(
            end_ts=now, resets_at=None, pct_end=None, thread_id="child",
            parent_id="root",
            token_recs=[(now - 300, "t2", 600)],
            model_items=[(now - 300, "t2", 15.0)],
        )
        other = SessionTokens(
            end_ts=now, resets_at=None, pct_end=None, thread_id="other",
            token_recs=[(now - 600, "t3", 300)],
            model_items=[(now - 600, "t3", 30.0)],
        )
        old = SessionTokens(
            end_ts=now, resets_at=None, pct_end=None, thread_id="root",
            token_recs=[(now - 7200, "t0", 9999)],
            model_items=[(now - 7200, "t0", 9999.0)],
        )
        stats = inference_stats([root, child, other, old], window_min=60, now=now)
        # root 对话：1500 tok / 45 s = 33.3；other：300 / 30 = 10；再对 2 个对话取平均
        self.assertEqual(stats["convs"], 2)
        self.assertAlmostEqual(stats["rate"], (1500 / 45 + 10) / 2)

    def test_inference_stats_empty(self):
        self.assertEqual(inference_stats([], now=100.0)["rate"], None)

    def test_dedup_resumed_chain(self):
        """续聊链两个文件只计最新（其累计含前史，不能重复求和）。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            conv = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
            old = root / f"rollout-2026-10-29T10-00-00-{conv}_11111111-2222-3333-4444-555555555555.jsonl"
            new = root / f"rollout-2026-10-30T10-00-00-{conv}_66666666-7777-8888-9999-000000000000.jsonl"
            old.write_text(_count_evt("2026-10-29T02:00:41Z", 100, 0, 10, "1.0", 1000),
                           encoding="utf-8")
            new.write_text(_count_evt("2026-10-30T02:00:41Z", 500, 200, 50, "3.0", 1000),
                           encoding="utf-8")
            ss = refresh(root)
            self.assertEqual(len(ss), 1)
            self.assertEqual(ss[0].total, 550)


class TestFitAndUsage(unittest.TestCase):
    def _sess(self, pct, total, resets=1000, end_ts=1.0):
        return SessionTokens(end_ts=end_ts, resets_at=resets, pct_end=pct,
                             input_t=total // 2, cached_t=total // 4,
                             output_t=total - total // 2 - total // 4)

    @staticmethod
    def _samples(pairs, resets=1000, start=1):
        """pairs: [(本次总 token, used%)] → 一个只有 count_samples 的会话。"""
        rows = [(float(start + i), float(pct), resets, int(total), 0, 0)
                for i, (total, pct) in enumerate(pairs)]
        return SessionTokens(end_ts=float(start + len(rows) - 1), resets_at=resets,
                             pct_end=pairs[-1][1], count_samples=rows)

    def test_fit_linear(self):
        # 累计 2M→2%，4M→4%，8M→8%：1% ≈ 1M token
        s = self._samples([(2_000_000, 2), (2_000_000, 4), (4_000_000, 8)])
        self.assertAlmostEqual(fit_tokens_per_pct([s]), 1_000_000, delta=1_000)

    def test_fit_needs_samples(self):
        self.assertIsNone(fit_tokens_per_pct([self._samples([(100, 1)])]))
        self.assertIsNone(fit_tokens_per_pct(
            [self._samples([(100, 1), (100, 1.5), (100, 1.8)])]))  # 跨度 < 2%

    def test_fit_uses_latest_window(self):
        """旧周期样本不参与新周期的换算。"""
        old = self._samples([(1_000_000, 1), (1_000_000, 2), (1_000_000, 3)],
                            resets=1000)
        new = self._samples([(4_000_000, 2), (4_000_000, 4), (8_000_000, 8)],
                            resets=2000, start=10)
        self.assertAlmostEqual(fit_tokens_per_pct([old, new]), 2_000_000, delta=1_000)

    def test_fit_merges_reset_jitter(self):
        """同一周期的 resets_at 抖动几秒应合并。"""
        a = self._samples([(2_000_000, 2), (2_000_000, 4)], resets=1000, start=1)
        b = self._samples([(4_000_000, 8)], resets=1005, start=3)
        self.assertAlmostEqual(fit_tokens_per_pct([a, b]), 1_000_000, delta=1_000)

    def test_window_usage_filters(self):
        ss = [self._sess(2, 100, end_ts=10), self._sess(2, 50, end_ts=20)]
        in_, cached, out = window_usage(ss, 15)
        self.assertEqual(in_ + cached + out, 50)

    def test_hit_rate_and_fmt(self):
        self.assertAlmostEqual(cache_hit_rate(25, 75), 0.75)
        self.assertIsNone(cache_hit_rate(0, 0))
        self.assertEqual(fmt_tok(999), "999")
        self.assertEqual(fmt_tok(35_000), "4万")
        self.assertEqual(fmt_tok(716_462_780), "7.16亿")


if __name__ == "__main__":
    unittest.main()
