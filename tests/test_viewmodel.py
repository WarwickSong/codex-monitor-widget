import unittest
from datetime import datetime, timedelta

from pools import PoolSnapshot
from usage import RateWindow, UsageSnapshot
from viewmodel import PoolTelemetry, QuotaStore, build_trend_series, fmt_reset_5h, normalize_error


class TestErrorAndFormatting(unittest.TestCase):
    def test_normalize_error(self):
        self.assertEqual(normalize_error("agy", "未安装 agy（Antigravity CLI）"), "未安装 agy")
        self.assertEqual(normalize_error("agy", "Please run agy login"), "未登录（请运行 agy login）")
        self.assertEqual(normalize_error("agy", "Not available with API key"), "API Key 登录不支持额度查询")
        self.assertEqual(normalize_error("codex", "Codex 登录令牌无效"), "未登录 Codex")
        self.assertTrue(len(normalize_error("agy", "x" * 100)) <= 64)

    def test_fmt_reset_5h(self):
        self.assertEqual(fmt_reset_5h(38 * 60), "38 分钟")
        self.assertEqual(fmt_reset_5h(2 * 3600), "2 小时")
        self.assertEqual(fmt_reset_5h(3600 + 49 * 60), "1 小时 49 分")
        self.assertEqual(fmt_reset_5h(0), "即将")


class TestQuotaStore(unittest.TestCase):
    def _win(self, used: float, win_min: int, reset_in_sec: float, now: float) -> RateWindow:
        return RateWindow(used_pct=used, window_minutes=win_min, resets_at=int(now + reset_in_sec))

    def test_focus_prefers_burst_over_fast_and_ok(self):
        now = datetime(2026, 12, 26, 18, 0).timestamp()
        store = QuotaStore()
        store.record_codex_success(UsageSnapshot(
            fetched_at=now,
            weekly=self._win(85.0, 10080, 3 * 86400, now),   # fast: 15% left
            five_hour=self._win(10.0, 300, 2 * 3600, now),
        ), now)
        store.record_agy_success({
            "gemini": PoolSnapshot(
                pool_id="gemini", label="Gemini", fetched_at=now,
                weekly=self._win(15.0, 10080, 5 * 86400, now),
                five_hour=self._win(10.0, 300, 3 * 3600, now),
            ),
            "claude": PoolSnapshot(
                pool_id="claude", label="Claude Opus", fetched_at=now,
                weekly=self._win(50.0, 10080, 3 * 86400, now),
                five_hour=self._win(92.0, 300, 38 * 60, now),   # burst: 8% left
            ),
        }, now)
        vm = store.build_view_model(now=now)
        self.assertEqual([p.pool_id for p in vm.pools], ["codex", "gemini", "claude"])
        self.assertEqual(vm.focus.pool_id, "claude")
        self.assertEqual(vm.focus.status, "burst")
        self.assertIn("38 分钟后恢复", vm.advice)
        self.assertIn("可先用 Gemini", vm.advice)
        self.assertEqual(vm.pools[2].shared_note, "与同组其他模型共用额度")

    def test_focus_picks_worst_fast_when_no_burst(self):
        now = datetime(2026, 12, 26, 18, 0).timestamp()
        store = QuotaStore()
        store.record_codex_success(UsageSnapshot(
            fetched_at=now,
            weekly=self._win(82.0, 10080, 3.3 * 86400, now),
            five_hour=self._win(15.0, 300, 2 * 3600, now),
        ), now)
        store.record_agy_success({
            "gemini": PoolSnapshot(
                pool_id="gemini", label="Gemini", fetched_at=now,
                weekly=self._win(20.0, 10080, 4 * 86400, now),
                five_hour=self._win(10.0, 300, 2 * 3600, now),
            ),
            "claude": PoolSnapshot(
                pool_id="claude", label="Claude Opus", fetched_at=now,
                weekly=self._win(86.0, 10080, 3.3 * 86400, now),
                five_hour=self._win(60.0, 300, 2 * 3600, now),
            ),
        }, now)
        vm = store.build_view_model(now=now)
        self.assertEqual(vm.focus.pool_id, "claude")
        self.assertEqual(vm.focus.status, "fast")
        self.assertIn("按现在的速度撑不到重置", vm.advice)
        self.assertIn("可多用 Gemini", vm.advice)

    def test_stale_after_three_consecutive_failures(self):
        now = datetime(2026, 12, 26, 18, 0).timestamp()
        store = QuotaStore()
        store.record_codex_success(UsageSnapshot(
            fetched_at=now,
            weekly=self._win(30.0, 10080, 4 * 86400, now),
        ), now)
        store.record_agy_success({
            "gemini": PoolSnapshot(
                pool_id="gemini", label="Gemini", fetched_at=now,
                weekly=self._win(10.0, 10080, 5 * 86400, now),
            ),
            "claude": PoolSnapshot(
                pool_id="claude", label="Claude Opus", fetched_at=now,
                weekly=self._win(40.0, 10080, 4 * 86400, now),
            ),
        }, now)
        # 2 failures -> not stale yet
        store.record_agy_error("timeout", now + 60)
        store.record_agy_error("timeout", now + 180)
        self.assertFalse(store.build_view_model(now=now + 180).is_stale)
        # 3rd failure -> stale, last-good data preserved
        store.record_agy_error("Please run agy login", now + 420)
        vm = store.build_view_model(now=now + 420)
        self.assertTrue(vm.is_stale)
        self.assertEqual(vm.stale_minutes, 7)
        self.assertEqual(vm.stale_error, "未登录（请运行 agy login）")
        self.assertAlmostEqual(vm.pools[1].weekly_remain_pct, 90.0)
        self.assertTrue(vm.pools[1].is_stale)
        self.assertFalse(vm.pools[0].is_stale)
        # recovery resets stale & backoff
        store.record_agy_success({
            "gemini": PoolSnapshot(
                pool_id="gemini", label="Gemini", fetched_at=now + 500,
                weekly=self._win(11.0, 10080, 5 * 86400, now + 500),
            ),
        }, now + 500)
        self.assertFalse(store.build_view_model(now=now + 500).is_stale)
        self.assertTrue(store.should_poll_agy(now + 501))

    def test_agy_never_succeeded_keeps_codex_healthy(self):
        now = datetime(2026, 12, 26, 18, 0).timestamp()
        store = QuotaStore()
        store.record_codex_success(UsageSnapshot(
            fetched_at=now,
            weekly=self._win(35.0, 10080, 4 * 86400, now),
        ), now)
        for dt in (0, 60, 180):
            store.record_agy_error("未安装 agy（Antigravity CLI）", now + dt)
        vm = store.build_view_model(now=now + 200)
        self.assertFalse(vm.is_stale)
        self.assertEqual(vm.pools[0].status, "ok")
        self.assertEqual(vm.pools[1].status, "unavail")
        self.assertEqual(vm.pools[1].error, "未安装 agy")
        self.assertEqual(vm.pools[2].status, "unavail")
        self.assertEqual(vm.focus.pool_id, "codex")

    def test_agy_exponential_backoff_capped_at_300s(self):
        store = QuotaStore()
        store.record_agy_error("timeout", 100.0)
        self.assertFalse(store.should_poll_agy(219.0))
        self.assertTrue(store.should_poll_agy(220.0))  # +120s
        store.record_agy_error("timeout", 220.0)
        self.assertFalse(store.should_poll_agy(459.0))
        self.assertTrue(store.should_poll_agy(460.0))  # +240s
        store.record_agy_error("timeout", 460.0)
        self.assertFalse(store.should_poll_agy(759.0))
        self.assertTrue(store.should_poll_agy(760.0))  # capped +300s
        store.record_agy_error("timeout", 760.0)
        self.assertTrue(store.should_poll_agy(1060.0))  # still capped +300s
        self.assertTrue(store.should_poll_agy(761.0, force=True))

    def test_remain_equiv_tokens_uses_median(self):
        now = datetime(2026, 12, 26, 18, 0).timestamp()
        store = QuotaStore()
        store.record_codex_success(UsageSnapshot(
            fetched_at=now,
            weekly=self._win(40.0, 10080, 4 * 86400, now),
        ), now)
        store.set_telemetry("codex", PoolTelemetry(per_pct_last=500_000, per_pct_med=300_000))
        vm = store.build_view_model(now=now)
        self.assertAlmostEqual(vm.pools[0].remain_equiv_tokens, 60.0 * 300_000)

    def test_build_trend_series_prepends_window_open_100_anchor_and_live_point(self):
        now = datetime(2026, 12, 26, 21, 30).timestamp()
        # Window opened 4.5h ago (resets in 7d - 4.5h)
        resets_at = int(now + 7 * 86400 - int(4.5 * 3600))
        store = QuotaStore()
        store.record_agy_success({
            "gemini": PoolSnapshot(
                pool_id="gemini", label="Gemini", fetched_at=now,
                weekly=RateWindow(6.0, 10080, resets_at),
            ),
            "claude": PoolSnapshot(
                pool_id="claude", label="Claude Opus", fetched_at=now,
                weekly=RateWindow(50.0, 10080, resets_at),
            ),
        }, now)
        vm = store.build_view_model(now=now)
        series = build_trend_series(vm, raw_trend={"gemini": [(now - 300, 94.2)]}, span_sec=86400.0, now=now)
        # Gemini gets (window_start, 100.0), (now-300, 94.2), (now, 94.0)
        self.assertGreaterEqual(len(series["gemini"]), 3)
        self.assertAlmostEqual(series["gemini"][0][1], 100.0)
        self.assertAlmostEqual(series["gemini"][-1][1], 94.0)
        # Claude had 0 raw polls yet, still gets (window_start, 100.0) -> (now, 50.0)
        self.assertEqual(len(series["claude"]), 2)
        self.assertAlmostEqual(series["claude"][0][1], 100.0)
        self.assertAlmostEqual(series["claude"][1][1], 50.0)

    def test_two_tier_alert_tight_vs_fast_thresholds(self):
        from unittest.mock import patch
        from forecast import Forecast, Scenario

        now = datetime(2026, 12, 26, 18, 0).timestamp()

        def make_fc(days_left, end_rem):
            sc = Scenario(rate_per_hour=1.0, end_remaining_pct=end_rem, hours_left=days_left * 24.0, days_left=days_left)
            return Forecast(
                rate_all=1.0,
                rate_wd=1.0,
                remaining_all_h=100.0,
                remaining_wd_h=72.0,
                working_day=sc,
                every_day=sc,
                fallback_wd=False,
            )

        def eval_status(w_used, reset_days, runway_days, end_rem):
            store = QuotaStore()
            store.record_codex_success(UsageSnapshot(
                fetched_at=now,
                weekly=self._win(w_used, 10080, reset_days * 86400, now),
                five_hour=self._win(10.0, 300, 3 * 3600, now),
            ), now)
            with patch("viewmodel.forecast", return_value=make_fc(runway_days, end_rem)):
                vm = store.build_view_model(now=now)
            return vm.pools[0].status, vm.advice

        # runway=6.1d vs reset=6.5d (remain=78%, deficit=0.4d >= 0.25d) -> tight
        st, adv = eval_status(22.0, 6.5, 6.1, -4.67)
        self.assertEqual(st, "tight")
        self.assertIn("当前节奏略紧", adv)

        # runway=6.4d vs reset=6.5d (deficit=0.1d < 0.25d) -> ok
        st, adv = eval_status(22.0, 6.5, 6.4, -1.0)
        self.assertEqual(st, "ok")
        self.assertIsNone(adv)

        # runway=0.9d vs reset=2.0d (remain=30%, <= 1.0d) -> fast
        st, _ = eval_status(70.0, 2.0, 0.9, -15.0)
        self.assertEqual(st, "fast")

        # runway=1.8d vs reset=4.0d (remain=30%, < reset * 0.5) -> fast
        st, _ = eval_status(70.0, 4.0, 1.8, -20.0)
        self.assertEqual(st, "fast")

        # Focus priority: fast > tight > ok
        store = QuotaStore()
        store.record_codex_success(UsageSnapshot(
            fetched_at=now,
            weekly=self._win(22.0, 10080, 6.5 * 86400, now),   # tight
            five_hour=self._win(10.0, 300, 3 * 3600, now),
        ), now)
        store.record_agy_success({
            "gemini": PoolSnapshot(
                pool_id="gemini", label="Gemini", fetched_at=now,
                weekly=self._win(10.0, 10080, 5.0 * 86400, now),  # ok
                five_hour=self._win(5.0, 300, 3 * 3600, now),
            ),
            "claude": PoolSnapshot(
                pool_id="claude", label="Claude Opus", fetched_at=now,
                weekly=self._win(88.0, 10080, 4.0 * 86400, now),  # fast (12% left < 15%)
                five_hour=self._win(10.0, 300, 3 * 3600, now),
            ),
        }, now)
        fc_map = {
            22.0: make_fc(6.1, -4.67),   # tight
            10.0: make_fc(25.0, 80.0),   # ok
            88.0: make_fc(1.5, -20.0),   # fast
        }
        with patch("viewmodel.forecast", side_effect=lambda used, *a, **kw: fc_map[used]):
            vm = store.build_view_model(now=now)
        self.assertEqual(vm.focus.pool_id, "claude")
        self.assertEqual(vm.focus.status, "fast")

        # Focus priority without fast: tight > ok
        store2 = QuotaStore()
        store2.record_codex_success(UsageSnapshot(
            fetched_at=now,
            weekly=self._win(22.0, 10080, 6.5 * 86400, now),   # tight
            five_hour=self._win(10.0, 300, 3 * 3600, now),
        ), now)
        store2.record_agy_success({
            "gemini": PoolSnapshot(
                pool_id="gemini", label="Gemini", fetched_at=now,
                weekly=self._win(10.0, 10080, 5.0 * 86400, now),  # ok
                five_hour=self._win(5.0, 300, 3 * 3600, now),
            ),
        }, now)
        with patch("viewmodel.forecast", side_effect=lambda used, *a, **kw: fc_map[used]):
            vm2 = store2.build_view_model(now=now)
        self.assertEqual(vm2.focus.pool_id, "codex")
        self.assertEqual(vm2.focus.status, "tight")
        self.assertIn("可多用 Gemini", vm2.advice)


if __name__ == "__main__":
    unittest.main()
