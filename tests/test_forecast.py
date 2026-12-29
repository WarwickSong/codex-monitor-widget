import unittest
from datetime import datetime

from forecast import forecast, working_hours_between


class TestWorkingHours(unittest.TestCase):
    def test_full_week(self):
        # 2026-10-12 是周一，完整一周工作日 = 5*24
        self.assertAlmostEqual(
            working_hours_between(datetime(2026, 10, 12), datetime(2026, 10, 19)), 120.0)

    def test_across_weekend(self):
        # 周五 23:00 → 周一 01:00：周五 1h + 周一 1h，周末不计
        self.assertAlmostEqual(
            working_hours_between(datetime(2026, 10, 16, 23), datetime(2026, 10, 19, 1)), 2.0)

    def test_empty_range(self):
        t = datetime(2026, 10, 15, 12)
        self.assertEqual(working_hours_between(t, t), 0.0)


class TestForecast(unittest.TestCase):
    NOW = datetime(2026, 10, 14, 12, 0)      # 周三
    RESETS = datetime(2026, 10, 16, 12, 0)   # 周五，48h 后

    def test_every_day_and_fallback(self):
        f = forecast(50.0, self.RESETS, 10080, now=self.NOW)
        # 窗口起点 = 10-16 12:00 − 7天 = 10-09 12:00（周五）→ 全程 120h
        self.assertAlmostEqual(f.rate_all, 50.0 / 120.0)
        self.assertAlmostEqual(f.remaining_all_h, 48.0)
        self.assertAlmostEqual(f.every_day.end_remaining_pct, 50.0 - (50.0 / 120.0) * 48.0)
        self.assertAlmostEqual(f.every_day.days_left, 120.0 / 24.0)  # 5.0 天
        # 无历史 → 保守回退：全部消耗视为工作日发生
        self.assertTrue(f.fallback_wd)
        # 窗口内工作日小时：周五12 + 周一24 + 周二24 + 周三12 = 72
        self.assertAlmostEqual(f.rate_wd, 50.0 / 72.0)
        # 距重置工作日小时：周三12 + 周四24 + 周五12 = 48（无周末）
        self.assertAlmostEqual(f.remaining_wd_h, 48.0)
        self.assertAlmostEqual(f.working_day.end_remaining_pct, 50.0 - (50.0 / 72.0) * 48.0)

    def test_working_day_hours_across_weekend(self):
        f = forecast(50.0, datetime(2026, 10, 19, 12, 0), 10080, now=self.NOW)
        # 周三12→周一12：周三12 + 周四24 + 周五24 + 周一12 = 72，周末不计
        self.assertAlmostEqual(f.remaining_wd_h, 72.0)

    def test_history_overrides_fallback(self):
        samples = [
            (datetime(2026, 10, 12, 12), 10.0),
            (datetime(2026, 10, 13, 12), 30.0),  # 周二 +20
            (datetime(2026, 10, 14, 12), 30.0),
            (datetime(2026, 10, 15, 12), 30.0),
            (datetime(2026, 10, 16, 12), 30.0),
        ]
        f = forecast(50.0, self.RESETS, 10080,
                     now=datetime(2026, 10, 16, 12), history_samples=samples)
        self.assertFalse(f.fallback_wd)
        self.assertAlmostEqual(f.rate_wd, 20.0 / 96.0)  # 观测期工作日 96h


class TestRatePooling(unittest.TestCase):
    def test_short_current_pools_previous(self):
        # 当前窗口只过了 24h，和上一周期合并；只累加正增量
        samples = [
            (datetime(2026, 10, 4, 12), 0.0),    # 周日
            (datetime(2026, 10, 5, 12), 10.0),   # 周一 +10
            (datetime(2026, 10, 10, 12), 10.0),
            (datetime(2026, 10, 11, 12), 10.0),  # 当前窗口起点
            (datetime(2026, 10, 12, 12), 30.0),  # 周一 +20
        ]
        f = forecast(30.0, datetime(2026, 10, 18, 12), 10080,
                     now=datetime(2026, 10, 12, 12), history_samples=samples)
        self.assertFalse(f.fallback_wd)
        # 上一窗口 +10/144h，当前 +20/24h
        self.assertAlmostEqual(f.rate_all, 30.0 / 168.0)
        # 上一窗口工作日 +10/120h，当前 +20/12h
        self.assertAlmostEqual(f.rate_wd, 30.0 / 132.0)

    def test_reset_negative_is_ignored(self):
        samples = [
            (datetime(2026, 10, 4, 12), 0.0),
            (datetime(2026, 10, 5, 12), 100.0),  # 上一周期打满
            (datetime(2026, 10, 11, 12), 0.0),   # 新周期从 0 开始
            (datetime(2026, 10, 11, 18), 20.0),
            (datetime(2026, 10, 12, 0), 15.0),   # 服务端回退 -5，跳过
            (datetime(2026, 10, 12, 12), 35.0),
        ]
        f = forecast(35.0, datetime(2026, 10, 18, 12), 10080,
                     now=datetime(2026, 10, 12, 12), history_samples=samples)
        self.assertFalse(f.fallback_wd)
        # 高水位累加：上一周期 100 + 当前 20 + (35-20)；-5 抖动不重复计入
        self.assertAlmostEqual(f.rate_all, 135.0 / 48.0)
        self.assertGreater(f.rate_all, 0)

    def test_replica_jitter_does_not_accumulate_phantom_burn(self):
        from datetime import timedelta
        t0 = datetime(2026, 12, 26, 21, 0)
        samples = [(t0, 5.92), (t0 + timedelta(hours=1), 9.66)]
        for i in range(100):
            samples.append((t0 + timedelta(hours=1, minutes=2 * i + 1), 9.85 if i % 2 == 0 else 9.66))
        samples.extend([
            (t0 + timedelta(hours=20), 13.12),
            (t0 + timedelta(hours=40), 11.56),
            (t0 + timedelta(hours=50), 0.0),
            (t0 + timedelta(hours=74), 2.11),
        ])
        now = t0 + timedelta(hours=74)
        resets = datetime(2027, 1, 2, 16, 57)
        f = forecast(2.11, resets, 10080, now=now, history_samples=samples)
        self.assertFalse(f.fallback_wd)
        self.assertGreater(f.every_day.days_left, 20.0)
        self.assertGreater(f.every_day.end_remaining_pct, 75.0)

    def test_mid_window_reset_starts_new_segment(self):
        samples = [
            (datetime(2026, 10, 10, 12), 0.0),
            (datetime(2026, 10, 11, 12), 12.0),
            (datetime(2026, 10, 12, 12), 0.0),
            (datetime(2026, 10, 14, 12), 5.0),
        ]
        f = forecast(5.0, datetime(2026, 10, 17, 12), 10080,
                     now=datetime(2026, 10, 14, 12), history_samples=samples)
        self.assertFalse(f.fallback_wd)
        self.assertAlmostEqual(f.rate_all, 17.0 / 96.0)

    def test_stable_current_ignores_previous(self):
        # 当前窗口已过 5 天，直接用当前窗口，不再混入上一周期
        samples = [
            (datetime(2026, 10, 1, 12), 0.0),
            (datetime(2026, 10, 2, 12), 90.0),   # 上一周期异常高
            (datetime(2026, 10, 9, 12), 0.0),
            (datetime(2026, 10, 11, 12), 20.0),
            (datetime(2026, 10, 14, 12), 30.0),
        ]
        f = forecast(30.0, datetime(2026, 10, 16, 12), 10080,
                     now=datetime(2026, 10, 14, 12), history_samples=samples)
        self.assertFalse(f.fallback_wd)
        self.assertAlmostEqual(f.rate_all, 30.0 / 120.0)

    def test_short_history_without_previous_falls_back(self):
        samples = [
            (datetime(2026, 10, 11, 12), 0.0),
            (datetime(2026, 10, 12, 12), 20.0),
        ]
        f = forecast(20.0, datetime(2026, 10, 18, 12), 10080,
                     now=datetime(2026, 10, 12, 12), history_samples=samples)
        self.assertTrue(f.fallback_wd)
        self.assertAlmostEqual(f.rate_all, 20.0 / 24.0)
        self.assertAlmostEqual(f.rate_wd, 20.0 / 12.0)

    def test_flat_history_falls_back(self):
        samples = [
            (datetime(2026, 10, 11, 12), 30.0),
            (datetime(2026, 10, 12, 12), 30.0),
        ]
        f = forecast(30.0, datetime(2026, 10, 18, 12), 10080,
                     now=datetime(2026, 10, 12, 12), history_samples=samples)
        self.assertTrue(f.fallback_wd)

    def test_weekend_cold_start_does_not_explode(self):
        # 2026-12-26 是周六：16:57 首次开窗，21:16 已用 5.9%，不应外推成 2.8 天或 0.3 个工作日
        now = datetime(2026, 12, 26, 21, 16)
        resets = datetime(2027, 1, 2, 16, 57)
        f = forecast(5.9, resets, 10080, now=now)
        self.assertTrue(f.fallback_wd)
        self.assertGreater(f.every_day.days_left, 12.0)
        self.assertGreater(f.every_day.end_remaining_pct, 50.0)
        self.assertGreater(f.working_day.days_left, 12.0)

    def test_monday_midnight_after_weekend_window_has_floor(self):
        # 周六 17:00 开窗，周一 00:05 已用 15%（工作日仅过 5 分钟），不应除以 0.5h
        now = datetime(2026, 12, 28, 0, 5)
        resets = datetime(2027, 1, 2, 17, 0)
        f = forecast(15.0, resets, 10080, now=now)
        self.assertAlmostEqual(f.rate_wd, 15.0 / 12.0)


if __name__ == "__main__":
    unittest.main()
