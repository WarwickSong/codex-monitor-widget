import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from tokens import (
    SessionTokens, cache_hit_rate, fmt_tok, inference_stats,
    marginal_series, marginal_token_stats, pretty_model_name, refresh,
    session_totals, window_usage,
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
        """一条模型响应的时长从首个输出项算到 token_usage_record。"""
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "rollout-2026-10-30T10-00-00-01a1-1.jsonl"
            record_ts = datetime.fromisoformat(
                "2026-10-30T02:00:47+00:00").timestamp()
            base = record_ts - 6.0
            f.write_text("\n".join([
                '{"timestamp":"2026-10-30T02:00:00Z","type":"session_meta",'
                '"payload":{"id":"child","parent_thread_id":"root",'
                '"thread_source":"user"}}',
                # 用户消息不是模型输出，不能当成本条响应的起点。
                '{"timestamp":"2026-10-30T02:00:41Z","type":"response_item",'
                '"payload":{"type":"message","role":"user",'
                '"internal_chat_message_metadata_passthrough":'
                '{"create_time":%.3f}}}' % (base - 100.0),
                # 工具调用是模型输出，create_time 在本条响应起点（base+1）。
                '{"timestamp":"2026-10-30T02:00:42Z","type":"response_item",'
                '"payload":{"type":"custom_tool_call","input":"x",'
                '"internal_chat_message_metadata_passthrough":'
                '{"turn_id":"t1","create_time":%.3f}}}' % (base + 1.0),
                '{"timestamp":"2026-10-30T02:00:44Z","type":"event_msg",'
                '"payload":{"type":"item_completed","turn_id":"t1",'
                '"item":{"type":"Reasoning"},"started_at_ms":%d,'
                '"completed_at_ms":%d}}' % ((base + 2.0) * 1000,
                                            (base + 2.5) * 1000),
                # 工具执行耗时不算模型生成时长。
                '{"timestamp":"2026-10-30T02:00:45Z","type":"event_msg",'
                '"payload":{"type":"item_completed","turn_id":"t1",'
                '"item":{"type":"CommandExecution"},"started_at_ms":1000,'
                '"completed_at_ms":9000}}',
                '{"timestamp":"2026-10-30T02:00:46Z","type":"response_item",'
                '"payload":{"type":"message","role":"assistant",'
                '"internal_chat_message_metadata_passthrough":'
                '{"create_time":%.3f}}}' % (base + 3.0),
                '{"timestamp":"2026-10-30T02:00:47Z","type":"token_usage_record",'
                '"payload":{"thread_id":"child","turn_id":"t1",'
                '"usage":{"output_tokens":120}}}',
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
            self.assertEqual(s.thread_source, "user")
            self.assertEqual(len(s.token_recs), 1)
            ts_rec, turn, out, secs = s.token_recs[0]
            self.assertAlmostEqual(ts_rec, record_ts, places=3)
            self.assertEqual((turn, out), ("t1", 120))
            # user message at base (02:00:41Z) -> token_usage_record at base+6 (02:00:47Z)
            self.assertAlmostEqual(secs, 6.0, places=3)
            # output_tokens 已含 reasoning_output_tokens
            self.assertEqual(len(s.count_samples), 1)
            ts, pct, resets, inp, cached, out = s.count_samples[0]
            self.assertEqual((pct, resets, inp, cached, out), (1.5, 1000, 120, 80, 30))

    def test_buffered_astra_response_uses_request_dispatch_time(self):
        """缓冲吐字模型（如 gpt-6.3-astra）应从工具输出回传起算，避免 5429/2.14s 虚高。"""
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "rollout-2026-12-29T12-06-00-01a2-astra.jsonl"
            end_ts = datetime.fromisoformat("2026-12-29T04:08:29.650+00:00").timestamp()
            burst_ms = int((end_ts - 2.0) * 1000)
            f.write_text("\n".join([
                '{"timestamp":"2026-12-29T04:06:11.735Z","type":"session_meta",'
                '"payload":{"id":"astra-1","model":"gpt-6.3-astra","thread_source":"user"}}',
                '{"timestamp":"2026-12-29T04:06:36.930Z","type":"response_item",'
                '"payload":{"type":"custom_tool_call_output","output":"ok"}}',
                '{"timestamp":"2026-12-29T04:08:27.655Z","type":"event_msg",'
                '"payload":{"type":"item_completed","item":{"type":"Reasoning"},'
                '"started_at_ms":%d,"completed_at_ms":%d}}' % (burst_ms, burst_ms),
                '{"timestamp":"2026-12-29T04:08:29.643Z","type":"response_item",'
                '"payload":{"type":"message","role":"assistant",'
                '"internal_chat_message_metadata_passthrough":{"create_time":%.3f}}}' % (end_ts - 2.14),
                '{"timestamp":"2026-12-29T04:08:29.650Z","type":"token_usage_record",'
                '"payload":{"thread_id":"astra-1","turn_id":"t1",'
                '"usage":{"output_tokens":5429}}}',
                _count_evt("2026-12-29T04:08:29.659Z", 208658, 206895, 5429, "5.0", 2000),
            ]), encoding="utf-8")
            s = session_totals(f, since_ts=0)
            self.assertEqual(len(s.token_recs), 1)
            _, _, out, secs = s.token_recs[0]
            self.assertEqual(out, 5429)
            self.assertAlmostEqual(secs, 112.72, places=2)
            stats = inference_stats([s], window_min=60.0, now=end_ts + 10.0)
            self.assertAlmostEqual(stats["rate"], 5429 / 112.72, delta=0.1)

    def test_throughput_fallback_and_sleep_gap_guard(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "rollout-2026-12-29T12-00-00-01a2-guard.jsonl"
            t_fb = datetime.fromisoformat("2026-12-29T04:00:10+00:00").timestamp()
            f.write_text("\n".join([
                '{"timestamp":"2026-12-29T04:00:00Z","type":"session_meta",'
                '"payload":{"id":"g1","model":"gpt-6.3-astra","thread_source":"user"}}',
                # 无 UserMessage / *_output 时退回输出项 create_time
                '{"timestamp":"2026-12-29T04:00:09Z","type":"response_item",'
                '"payload":{"type":"message","role":"assistant",'
                '"internal_chat_message_metadata_passthrough":{"create_time":%.3f}}}' % (t_fb - 4.0),
                '{"timestamp":"2026-12-29T04:00:10Z","type":"token_usage_record",'
                '"payload":{"thread_id":"g1","turn_id":"t1","usage":{"output_tokens":200}}}',
                # 跨睡眠超过 10 分钟的异常间隔应忽略
                '{"timestamp":"2026-12-29T04:01:00Z","type":"response_item",'
                '"payload":{"type":"custom_tool_call_output","output":"ok"}}',
                '{"timestamp":"2026-12-29T04:15:00Z","type":"token_usage_record",'
                '"payload":{"thread_id":"g1","turn_id":"t2","usage":{"output_tokens":500}}}',
                _count_evt("2026-12-29T04:15:00Z", 100, 0, 700, "1.0", 2000),
            ]), encoding="utf-8")
            s = session_totals(f, since_ts=0)
            self.assertEqual(len(s.token_recs), 1)
            self.assertAlmostEqual(s.token_recs[0][3], 4.0, places=3)

    def test_inference_stats_groups_subagents_and_averages(self):
        now = 100_000.0
        root = SessionTokens(
            end_ts=now, resets_at=None, pct_end=None, thread_id="root",
            token_recs=[(now - 600, "t1", 900, 30.0)],
        )
        child = SessionTokens(
            end_ts=now, resets_at=None, pct_end=None, thread_id="child",
            parent_id="root",
            token_recs=[(now - 300, "t2", 600, 15.0)],
        )
        other = SessionTokens(
            end_ts=now, resets_at=None, pct_end=None, thread_id="other",
            token_recs=[(now - 600, "t3", 300, 30.0)],
        )
        old = SessionTokens(
            end_ts=now, resets_at=None, pct_end=None, thread_id="root",
            token_recs=[(now - 7200, "t0", 9999, 9999.0)],
        )
        stats = inference_stats([root, child, other, old], window_min=60, now=now)
        # root 对话：1500 tok / 45 s = 33.3；other：300 / 30 = 10；再对 2 个对话取中位
        self.assertEqual(stats["convs"], 2)
        self.assertAlmostEqual(stats["rate"], (1500 / 45 + 10) / 2)

    def test_inference_stats_skips_short_samples_and_uses_median(self):
        now = 100_000.0
        def sess(name, out, secs):
            return SessionTokens(
                end_ts=now, resets_at=None, pct_end=None, thread_id=name,
                token_recs=[(now - 60, name, out, secs)],
            )
        short = sess("short", 586, 0.6)       # 0.6s 的短样本应剔除
        a = sess("a", 800, 10.0)              # 80
        b = sess("b", 2400, 24.0)             # 100
        c = sess("c", 900, 6.0)               # 150
        stats = inference_stats([short, a, b, c], window_min=60, now=now)
        self.assertEqual(stats["convs"], 3)
        self.assertAlmostEqual(stats["rate"], 100.0)  # 中位，而非均值 110
        only_short = inference_stats([short], window_min=60, now=now)
        self.assertIsNone(only_short["rate"])

    def test_inference_stats_excludes_guardian_review(self):
        """内部安全复核是 codex-auto-review，不能混进主模型速度。"""
        now = 100_000.0
        root = SessionTokens(
            end_ts=now, resets_at=None, pct_end=None, thread_id="root",
            thread_source="user",
            token_recs=[(now - 60, "t1", 600, 10.0)],
        )
        guardian = SessionTokens(
            end_ts=now, resets_at=None, pct_end=None, thread_id="review",
            parent_id="root", thread_source="guardian_review",
            token_recs=[(now - 60, "t9", 5000, 10.0)],
        )
        stats = inference_stats([root, guardian], window_min=60, now=now)
        self.assertEqual(stats["convs"], 1)
        self.assertAlmostEqual(stats["rate"], 60.0)
        self.assertEqual(stats["out"], 600)
        self.assertAlmostEqual(stats["secs"], 10.0)

    def test_inference_stats_skips_samples_without_duration(self):
        now = 100_000.0
        s = SessionTokens(
            end_ts=now, resets_at=None, pct_end=None, thread_id="root",
            token_recs=[(now - 60, "t1", 800, 0.0), (now - 60, "t1", 0, 5.0)],
        )
        self.assertIsNone(inference_stats([s], window_min=60, now=now)["rate"])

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


class TestMarginalAndUsage(unittest.TestCase):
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

    def test_last_one_percent_uniform(self):
        # 每 1% 都消耗 1M token
        s = self._samples([(1_000_000, 0), (1_000_000, 1), (1_000_000, 2),
                           (1_000_000, 3), (1_000_000, 4)])
        r = marginal_token_stats([s])
        self.assertAlmostEqual(r["last"], 1_000_000, delta=1)
        self.assertAlmostEqual(r["median"], 1_000_000, delta=1)

    def test_marginal_excludes_cached_input_tokens(self):
        rows = [
            (float(1 + i), float(pct), 1000, 1_000_000, 900_000, 50_000)
            for i, pct in enumerate((0, 1, 2, 3))
        ]
        s = SessionTokens(end_ts=4.0, resets_at=1000, pct_end=3.0, count_samples=rows)
        r = marginal_token_stats([s])
        self.assertAlmostEqual(r["last"], 150_000, delta=1)
        self.assertAlmostEqual(r["median"], 150_000, delta=1)
        series = marginal_series([s])
        self.assertEqual([round(x["v"]) for x in series], [150_000, 150_000, 150_000])

    def test_last_one_percent_nonuniform(self):
        s = self._samples([(500_000, 0), (1_500_000, 1), (500_000, 2),
                           (2_500_000, 3), (1_000_000, 4)])
        r = marginal_token_stats([s])
        # 最近 1%（3→4）是 1M；近 4 个 1% 为 1M / 2.5M / 0.5M / 1.5M
        self.assertAlmostEqual(r["last"], 1_000_000, delta=1)
        self.assertAlmostEqual(r["median"], 1_250_000, delta=1)

    def test_needs_one_percent_span(self):
        self.assertIsNone(marginal_token_stats(
            [self._samples([(100, 0), (100, 0.5), (100, 0.8)])]))

    def test_uses_latest_window(self):
        old = self._samples([(1_000_000, 0), (1_000_000, 1), (1_000_000, 2)],
                            resets=1000, start=1)
        new = self._samples([(2_000_000, 0), (2_000_000, 1), (2_000_000, 2)],
                            resets=2000, start=10)
        r = marginal_token_stats([old, new])
        self.assertAlmostEqual(r["last"], 2_000_000, delta=1)

    def test_merges_reset_jitter(self):
        a = self._samples([(1_000_000, 0), (1_000_000, 1)], resets=1000, start=1)
        b = self._samples([(1_000_000, 2)], resets=1005, start=3)
        r = marginal_token_stats([a, b])
        self.assertAlmostEqual(r["last"], 1_000_000, delta=1)

    def test_small_drop_is_treated_as_jitter(self):
        s = self._samples([(1_000_000, 0), (1_000_000, 1), (1_000_000, 2),
                           (1_000_000, 1.5), (1_000_000, 3)])
        r = marginal_token_stats([s])
        # 1.5% 的回落不另起一段；[2,3] 区间含回落期间和跨到 3 的两次调用
        self.assertAlmostEqual(r["last"], 2_000_000, delta=1)

    def test_series_across_windows(self):
        old = self._samples([(1_000_000, 0), (1_000_000, 1), (1_000_000, 2),
                             (1_000_000, 3)], resets=1000, start=1)
        new = self._samples([(2_000_000, 0), (2_000_000, 1), (2_000_000, 2)],
                            resets=2000, start=10)
        series = marginal_series([old, new], limit=100)
        self.assertEqual([round(x["v"] / 1e6) for x in series], [1, 1, 1, 2, 2])
        self.assertEqual([x["w"] for x in series], [1, 1, 1, 2, 2])

    def test_series_skips_partial_buckets(self):
        s = self._samples([(1_000_000, 0), (1_000_000, 1), (1_000_000, 2.4)])
        series = marginal_series([s])
        self.assertEqual(len(series), 2)  # 0→1、1→2；2→3 尚未走完

    def test_series_joins_mid_window(self):
        s = self._samples([(1_000_000, 1), (1_000_000, 2), (1_000_000, 3)])
        series = marginal_series([s])
        self.assertEqual(len(series), 2)  # 0→1 是残缺区间，跳过

    def test_series_limit(self):
        vals = [(1_000_000, p) for p in range(6)]
        series = marginal_series([self._samples(vals)], limit=3)
        self.assertEqual(len(series), 3)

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

    def test_pretty_model_name(self):
        self.assertEqual(pretty_model_name("gemini-4-carbon-high"), "Carbon")
        self.assertEqual(pretty_model_name("gemini-4-helium-medium"), "Helium")
        self.assertEqual(pretty_model_name("gemini-4-neon-xhigh"), "Neon")
        self.assertEqual(pretty_model_name("gemini-4-hydrogen-low"), "Hydrogen")
        self.assertEqual(pretty_model_name("claude-opus-5-5-high"), "Opus 5.5")
        self.assertEqual(pretty_model_name("claude-sonnet-4-5-thinking"), "Sonnet 4.5")
        self.assertEqual(pretty_model_name("gpt-5.4-high"), "GPT-5.4")
        self.assertEqual(pretty_model_name("gpt-5-codex"), "GPT-5 Codex")
        self.assertEqual(pretty_model_name("o4-mini"), "o4-mini")
        self.assertIsNone(pretty_model_name(None))
        self.assertIsNone(pretty_model_name(""))

    def test_codex_model_captured_in_session_and_inference_stats(self):
        now = 100_000.0
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "rollout-2026-10-30T10-00-00-01a1-1.jsonl"
            f.write_text("\n".join([
                '{"timestamp":"2026-10-30T02:00:00Z","type":"session_meta",'
                '"payload":{"id":"r1","model":"gpt-5.4"}}',
                _count_evt("2026-10-30T02:00:41Z", 100, 0, 10, "1.0", 1000),
            ]), encoding="utf-8")
            s = session_totals(f)
            self.assertEqual(s.model, "gpt-5.4")
        s1 = SessionTokens(
            end_ts=now - 300, resets_at=None, pct_end=None, thread_id="r1",
            model="gpt-5-mini", token_recs=[(now - 300, "t1", 4000, 20.0)],
        )
        s2 = SessionTokens(
            end_ts=now, resets_at=None, pct_end=None, thread_id="r2",
            model="gpt-5.4", token_recs=[(now - 20, "t2", 900, 9.0)],
        )
        stats = inference_stats([s1, s2], window_min=60, now=now)
        self.assertEqual(stats["model"], "GPT-5.4")


if __name__ == "__main__":
    unittest.main()
