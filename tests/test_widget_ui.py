import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

import history
from pools import PoolSnapshot
from usage import RateWindow, UsageSnapshot
from viewmodel import PoolTelemetry
from widget import QuotaWidget

_APP = QApplication.instance() or QApplication([])


class TestWidgetUI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old = (history.DATA_DIR, history.HISTORY_FILE, history.SETTINGS_FILE)
        history.DATA_DIR = Path(self.tmp.name)
        history.HISTORY_FILE = history.DATA_DIR / "history.jsonl"
        history.SETTINGS_FILE = history.DATA_DIR / "settings.json"
        self.w = QuotaWidget(enable_tray=False)

    def tearDown(self):
        self.w.close()
        self.w.deleteLater()
        _APP.processEvents()
        history.DATA_DIR, history.HISTORY_FILE, history.SETTINGS_FILE = self._old
        self.tmp.cleanup()

    def _populate_burst(self):
        now = datetime.now().timestamp()
        self.w.submit_codex(UsageSnapshot(
            fetched_at=now,
            weekly=RateWindow(38.0, 10080, int(now + 3.5 * 86400)),
            five_hour=RateWindow(12.0, 300, int(now + 2 * 3600)),
        ))
        self.w.submit_agy({
            "gemini": PoolSnapshot(
                pool_id="gemini", label="Gemini", fetched_at=now,
                weekly=RateWindow(20.0, 10080, int(now + 4.6 * 86400)),
                five_hour=RateWindow(6.0, 300, int(now + 3 * 3600)),
            ),
            "claude": PoolSnapshot(
                pool_id="claude", label="Claude Opus", fetched_at=now,
                weekly=RateWindow(54.0, 10080, int(now + 3.3 * 86400)),
                five_hour=RateWindow(92.0, 300, int(now + 38 * 60)),
            ),
        })
        self.w.submit_telemetry("codex", PoolTelemetry(
            in_t=2_000_000, cached_t=40_000_000, out_t=1_800_000, hit_rate=0.81,
            per_pct_last=330_000, per_pct_med=310_000,
            eq_series=[{"v": 280_000, "w": 1}, {"v": 310_000, "w": 1}, {"v": 330_000, "w": 2}],
            speed=102.0, speed_convs=1, model_name="GPT-5.4",
        ))
        self.w.submit_telemetry("gemini", PoolTelemetry(
            in_t=3_000_000, cached_t=58_000_000, out_t=2_600_000, hit_rate=0.88,
            per_pct_last=460_000, per_pct_med=480_000,
            eq_series=[{"v": 440_000, "w": 1}, {"v": 490_000, "w": 1}],
            speed=270.0, speed_convs=1, model_name="Helium",
        ))
        self.w.submit_telemetry("claude", PoolTelemetry(
            in_t=1_000_000, cached_t=14_000_000, out_t=620_000, hit_rate=0.76,
            per_pct_last=150_000, per_pct_med=140_000,
            eq_series=[{"v": 130_000, "w": 1}, {"v": 150_000, "w": 1}],
            speed=64.0, speed_convs=1, model_name="Opus 5.5",
        ))
        _APP.processEvents()

    def test_default_theme_and_switching_persists(self):
        self.assertEqual(self.w.theme_id, "dark_glass")
        self._populate_burst()
        for tid in ("clear_glass", "instrument", "dark_glass"):
            self.w.set_theme(tid)
            self.assertEqual(self.w.theme_id, tid)
            self.assertEqual(history.load_settings().get("theme"), tid)
            pill_pm = self.w.grab()
            self.assertFalse(pill_pm.isNull())
            self.w._expand()
            _APP.processEvents()
            pop_pm = self.w.popup.grab()
            self.assertFalse(pop_pm.isNull())

    def test_hover_pin_hidden_by_default_and_toggles_setting(self):
        self.assertTrue(self.w.pin.isHidden())
        self.w.enterEvent(QEvent(QEvent.Enter))
        _APP.processEvents()
        self.assertFalse(self.w.pin.isHidden())
        self.w._set_pinned(False)
        self.assertFalse(history.load_settings().get("pinned"))
        self.w.leaveEvent(QEvent(QEvent.Leave))
        _APP.processEvents()
        self.assertTrue(self.w.pin.isHidden())

    def test_row_expand_grows_popup_and_collapsing_shrinks_popup_back(self):
        self._populate_burst()
        self.w._expand()
        _APP.processEvents()
        collapsed_h = self.w.popup.height()
        self.w.toggle_row("claude")
        _APP.processEvents()
        self.assertEqual(self.w.open_pool_id, "claude")
        expanded_h = self.w.popup.height()
        self.assertGreater(expanded_h, collapsed_h)
        row = self.w._row_widgets["claude"]
        detail = row.detail_text_for_test()
        self.assertIn("与同组其他模型共用额度", detail)
        self.assertIn("不含缓存", detail)
        self.assertIn("76%（1400万）", detail)
        self.assertIn("本周新输入 / 输出", detail)
        self.assertIn("100万 / 62万", detail)
        self.w.toggle_row("claude")
        _APP.processEvents()
        self.assertIsNone(self.w.open_pool_id)
        self.assertEqual(self.w.popup.height(), collapsed_h)

    def test_multi_pool_trend_card_toggles_range_and_renders_all_themes(self):
        self._populate_burst()
        self.w._expand()
        _APP.processEvents()
        trend_card = self.w.popup.trend_card
        self.assertEqual(trend_card.range_key, "24h")
        trend_card.toggle_range()
        _APP.processEvents()
        self.assertEqual(trend_card.range_key, "7d")
        self.assertEqual(history.load_settings().get("trend_range"), "7d")
        for tid in ("dark_glass", "clear_glass", "instrument"):
            self.w.set_theme(tid)
            _APP.processEvents()
            pm = trend_card.grab()
            self.assertFalse(pm.isNull())

    def test_stale_and_agy_uninstalled_states_render(self):
        now = datetime.now().timestamp()
        self.w.submit_codex(UsageSnapshot(
            fetched_at=now,
            weekly=RateWindow(30.0, 10080, int(now + 4 * 86400)),
        ))
        for dt in (0, 60, 180):
            self.w.submit_agy_error("未安装 agy（Antigravity CLI）", now + dt)
        _APP.processEvents()
        self.assertFalse(self.w.view_model.is_stale)
        self.assertEqual(self.w.view_model.pools[1].error, "未安装 agy")

        # Now push codex into stale state (3 consecutive errors after success)
        for dt in (60, 120, 180):
            self.w.submit_codex(UsageSnapshot(fetched_at=now + dt, error="timeout"))
        _APP.processEvents()
        self.assertTrue(self.w.view_model.is_stale)
        for tid in ("dark_glass", "clear_glass", "instrument"):
            self.w.set_theme(tid)
            self.assertFalse(self.w.grab().isNull())
            self.w._expand()
            _APP.processEvents()
            self.assertFalse(self.w.popup.grab().isNull())

    def test_dpi_mismatch_detection_and_recovery_recreates_handle(self):
        from unittest.mock import patch
        from widget import _win_dpi_mismatch

        self.w.show()
        _APP.processEvents()
        old_hwnd = int(self.w.winId())
        lw, lh = self.w.width(), self.w.height()

        with patch("widget.ctypes.windll.user32.GetDpiForWindow", return_value=144), \
             patch("widget.get_window_phys_rect", return_value=(0, 0, lw, lh)):
            self.assertTrue(_win_dpi_mismatch(self.w))

        with patch("widget.ctypes.windll.user32.GetDpiForWindow", return_value=144), \
             patch("widget.get_window_phys_rect", return_value=(0, 0, round(lw * 1.5), round(lh * 1.5))), \
             patch.object(self.w, "devicePixelRatioF", return_value=1.5):
            self.assertFalse(_win_dpi_mismatch(self.w))

        recovered = self.w._recover_dpi_scale(force=True)
        _APP.processEvents()
        self.assertTrue(recovered)
        self.assertTrue(self.w.isVisible())
        self.assertNotEqual(int(self.w.winId()), old_hwnd)

    def test_popup_offscreen_render_has_no_graphics_effect_drift(self):
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QImage, QRegion
        from PySide6.QtWidgets import QWidget

        self._populate_burst()
        self.w.set_theme("clear_glass")
        self.w._expand()
        _APP.processEvents()
        self.assertIsNone(self.w.popup._rows_container.graphicsEffect())
        self.assertIsNone(self.w.popup.trend_card.graphicsEffect())
        dpr = float(self.w.popup.devicePixelRatioF()) or 1.0
        rw = round(self.w.popup.width() * dpr)
        rh = round(self.w.popup.height() * dpr)
        img = QImage(rw, rh, QImage.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(0)
        flags = QWidget.RenderFlag.DrawWindowBackground | QWidget.RenderFlag.DrawChildren
        self.w.popup.render(img, QPoint(0, 0), QRegion(), flags)
        self.assertFalse(img.isNull())
        self.assertEqual(img.pixelColor(1, 1).alpha(), 0)
        self.assertGreater(img.pixelColor(rw // 2, rh // 2).alpha(), 150)

    def test_tight_status_renders_across_all_themes(self):
        from unittest.mock import patch
        from forecast import Forecast, Scenario

        now = datetime.now().timestamp()
        fc_tight = Forecast(
            rate_all=1.0,
            rate_wd=1.0,
            remaining_all_h=156.0,
            remaining_wd_h=108.0,
            working_day=Scenario(rate_per_hour=1.0, end_remaining_pct=-2.0, hours_left=4.4 * 24.0, days_left=4.4),
            every_day=Scenario(rate_per_hour=1.0, end_remaining_pct=-4.67, hours_left=6.1 * 24.0, days_left=6.1),
            fallback_wd=False,
        )
        fc_ok = Forecast(
            rate_all=0.2,
            rate_wd=0.2,
            remaining_all_h=144.0,
            remaining_wd_h=108.0,
            working_day=Scenario(rate_per_hour=0.2, end_remaining_pct=75.0, hours_left=14.0 * 24.0, days_left=14.0),
            every_day=Scenario(rate_per_hour=0.2, end_remaining_pct=75.0, hours_left=20.0 * 24.0, days_left=20.0),
            fallback_wd=False,
        )
        with patch("viewmodel.forecast", side_effect=lambda used, *a, **kw: fc_tight if used >= 20.0 else fc_ok):
            self.w.submit_codex(UsageSnapshot(
                fetched_at=now,
                weekly=RateWindow(22.0, 10080, int(now + 6.5 * 86400)),
                five_hour=RateWindow(10.0, 300, int(now + 2 * 3600)),
            ))
            self.w.submit_agy({
                "gemini": PoolSnapshot(
                    pool_id="gemini", label="Gemini", fetched_at=now,
                    weekly=RateWindow(5.0, 10080, int(now + 6.0 * 86400)),
                    five_hour=RateWindow(5.0, 300, int(now + 3 * 3600)),
                ),
                "claude": PoolSnapshot(
                    pool_id="claude", label="Claude Opus", fetched_at=now,
                    weekly=RateWindow(50.0, 10080, int(now + 3.7 * 86400)),
                    five_hour=RateWindow(10.0, 300, int(now + 2 * 3600)),
                ),
            })
            _APP.processEvents()
        self.assertEqual(self.w.view_model.pools[0].status, "tight")
        self.assertEqual(self.w.view_model.pools[1].status, "ok")
        self.assertEqual(self.w.view_model.focus.status, "tight")
        for tid in ("dark_glass", "clear_glass", "instrument"):
            self.w.set_theme(tid)
            self.assertFalse(self.w.grab().isNull())
            self.w._expand()
            _APP.processEvents()
            self.assertFalse(self.w.popup.grab().isNull())


if __name__ == "__main__":
    unittest.main()
