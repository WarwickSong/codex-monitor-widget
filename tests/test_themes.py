import unittest
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath
from PySide6.QtWidgets import QApplication

from themes import THEME_LABELS, THEME_ORDER, get_theme
from themes.base import parse_color
from themes.icons import (
    draw_activity_rings,
    draw_chevron,
    draw_dot_matrix,
    draw_instrument_scale,
    draw_model_icon,
    draw_warning_icon,
)
from themes.wallpaper import WallpaperBlurCache, fit_wallpaper
from themes.live_backdrop import LiveBackdropManager, blur_bgra_frame, set_exclude_from_capture
from viewmodel import PoolTelemetry, PoolView

_APP = QApplication.instance() or QApplication([])


def _sample_pool(pool_id="codex", status="ok", w=62.0, h=88.0, t=50.0) -> PoolView:
    return PoolView(
        pool_id=pool_id,
        label={"codex": "Codex", "gemini": "Gemini", "claude": "Claude Opus"}.get(pool_id, pool_id),
        short_label={"codex": "Codex", "gemini": "Gemini", "claude": "Opus"}.get(pool_id, pool_id),
        status=status,
        weekly_remain_pct=w,
        five_hour_remain_pct=h,
        reset_weekly_days=3.5,
        reset_5h_text="2 小时",
        time_cursor_pct=t,
        runway_days=4.5,
        wd_runway_days=3.2,
        wd_remaining_days=2.5,
        remain_equiv_tokens=18_600_000.0,
        telemetry=PoolTelemetry(per_pct_med=300_000, speed=102.0, model_name="Helium"),
        shared_note="与同组其他模型共用额度" if pool_id == "claude" else None,
        error=None,
        is_stale=False,
    )


class TestThemeRegistry(unittest.TestCase):
    def test_order_and_fallback(self):
        self.assertEqual(THEME_ORDER, ("clear_glass", "dark_glass", "instrument"))
        for tid in THEME_ORDER:
            th = get_theme(tid)
            self.assertEqual(th.id, tid)
            self.assertIn(tid, THEME_LABELS)
            self.assertTrue(th.menu_qss())
            # 所有颜色令牌必须能解析为有效的 QColor
            for attr in ("text_main", "text_sub", "text_faint", "accent_red",
                         "accent_warn", "pin_active", "pin_inactive",
                         "divider_color", "spark_median_color"):
                c = parse_color(getattr(th, attr))
                self.assertTrue(c.isValid(), f"{tid}.{attr} invalid: {getattr(th, attr)}")
        self.assertEqual(get_theme("nonexistent").id, "dark_glass")

    def test_parse_color_rgba(self):
        c = parse_color("rgba(255, 255, 255, 0.72)")
        self.assertTrue(c.isValid())
        self.assertEqual((c.red(), c.green(), c.blue()), (255, 255, 255))
        self.assertAlmostEqual(c.alpha(), 184, delta=1)


class TestWallpaperBlur(unittest.TestCase):
    def test_fit_wallpaper_modes(self):
        src = QImage(400, 100, QImage.Format_RGB32)
        src.fill(QColor("#336699"))
        for style in ("10", "6", "2", "0"):
            out = fit_wallpaper(src, 200, 200, style=style, tile="0")
            self.assertEqual((out.width(), out.height()), (200, 200))

    def test_padded_blur_has_no_edge_bleed_and_rounded_corner_is_transparent(self):
        src = QImage(640, 360, QImage.Format_RGB32)
        p0 = QPainter(src)
        grad = QLinearGradient(0, 0, 640, 360)
        grad.setColorAt(0.0, QColor("#ff6644"))
        grad.setColorAt(1.0, QColor("#3366ff"))
        p0.fillRect(0, 0, 640, 360, grad)
        p0.end()

        cache = WallpaperBlurCache()
        pm, avg_lum = cache.bake_image(src, 640, 360, dpr=1.0, style="10", tile="0", radius=24)
        img = pm.toImage()
        self.assertEqual((img.width(), img.height()), (640, 360))
        self.assertEqual(img.pixelColor(0, 0).alpha(), 255)
        self.assertEqual(img.pixelColor(639, 359).alpha(), 255)
        self.assertTrue(20.0 < avg_lum < 240.0)

        # Clip to a 28px rounded rect and confirm corners outside radius stay transparent
        canvas = QImage(160, 120, QImage.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.transparent)
        p = QPainter(canvas)
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, 160, 120), 28, 28)
        p.setClipPath(path)
        p.drawPixmap(QRectF(0, 0, 160, 120), pm, QRectF(0, 0, 160, 120))
        p.end()
        self.assertEqual(canvas.pixelColor(1, 1).alpha(), 0)
        self.assertEqual(canvas.pixelColor(80, 60).alpha(), 255)

    def test_missing_wallpaper_returns_none(self):
        cache = WallpaperBlurCache()
        self.assertIsNone(cache.load_image(Path(r"Z:\definitely_missing_wallpaper_12345.jpg")))


class TestLiveBackdrop(unittest.TestCase):
    def test_blur_bgra_frame_crops_bleed_and_computes_luminance(self):
        from PySide6.QtWidgets import QWidget
        cw, ch = 240, 180
        src = QImage(cw, ch, QImage.Format_RGB32)
        p0 = QPainter(src)
        grad = QLinearGradient(0, 0, cw, ch)
        grad.setColorAt(0.0, QColor("#22d3ee"))
        grad.setColorAt(1.0, QColor("#6366f1"))
        p0.fillRect(0, 0, cw, ch, grad)
        p0.end()
        buf = bytes(src.constBits())

        res = blur_bgra_frame(buf, cw, ch, pad_x=24, pad_y=24, rw=192, rh=132)
        self.assertIsNotNone(res)
        pm, lum = res
        self.assertFalse(pm.isNull())
        self.assertTrue(30.0 < lum < 230.0)
        self.assertEqual(pm.toImage().pixelColor(pm.width() // 2, pm.height() // 2).alpha(), 255)

        mgr = LiveBackdropManager()
        w = QWidget()
        w.resize(128, 88)
        mgr.register(w)
        self.assertTrue(set_exclude_from_capture(w, True) in (True, False))
        mgr.inject_frame_for_test(w, pm, lum)
        canvas = QImage(128, 88, QImage.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.transparent)
        p = QPainter(canvas)
        path = QPainterPath()
        path.addRoundedRect(QRectF(8, 8, 112, 72), 28, 28)
        painted_lum = mgr.paint_for_widget(p, w, path)
        p.end()
        self.assertIsNotNone(painted_lum)
        self.assertEqual(canvas.pixelColor(9, 9).alpha(), 0)
        self.assertEqual(canvas.pixelColor(64, 44).alpha(), 255)
        mgr.shutdown()
        w.close()

    def test_worker_thread_delivers_frame_for_64bit_widget_id(self):
        import time
        from unittest.mock import patch
        from PySide6.QtWidgets import QWidget

        mgr = LiveBackdropManager()
        w = QWidget()
        w.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool)
        w.setAttribute(Qt.WA_TranslucentBackground)
        w.resize(160, 80)
        w.move(100, 100)
        w.show()
        _APP.processEvents()

        def fake_capture(_x, _y, cw, ch):
            # 实色 #336699 BGRA
            return bytes((0x99, 0x66, 0x33, 0xFF)) * (cw * ch)

        try:
            with patch("themes.live_backdrop.capture_screen_bgra", side_effect=fake_capture):
                mgr.register(w)
                mgr.set_enabled(True)
                deadline = time.monotonic() + 1.5
                while id(w) not in mgr._frames and time.monotonic() < deadline:
                    _APP.processEvents()
                    time.sleep(0.02)
            self.assertIn(id(w), mgr._frames)
            pm, lum = mgr._frames[id(w)]
            self.assertFalse(pm.isNull())
            self.assertTrue(40.0 < lum < 180.0)
        finally:
            mgr.shutdown()
            w.close()

    def test_drag_snapshot_slices_by_window_position_without_recapture(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QWidget

        mgr = LiveBackdropManager()
        w = QWidget()
        w.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool)
        w.setAttribute(Qt.WA_TranslucentBackground)
        w.resize(120, 80)
        w.show()
        _APP.processEvents()

        # 左半边深色 #101018，右半边浅色 #f0f4ff（400x200 BGRA）
        row = bytes((0x18, 0x10, 0x10, 0xFF)) * 200 + bytes((0xFF, 0xF4, 0xF0, 0xFF)) * 200
        two_tone = row * 200
        calls = {"n": 0}

        def fake_capture(_x, _y, cw, ch):
            calls["n"] += 1
            return two_tone if (cw, ch) == (400, 200) else bytes((0x80, 0x80, 0x80, 0xFF)) * (cw * ch)

        try:
            with patch("themes.live_backdrop._virtual_screen_rect", return_value=(0, 0, 400, 200)), \
                 patch("themes.live_backdrop.capture_screen_bgra", side_effect=fake_capture):
                mgr.register(w)
                mgr._enabled = True  # 不启动后台线程，专门验证拖动快照切片
                mgr.begin_drag()
                self.assertTrue(mgr.is_dragging)
                self.assertEqual(calls["n"], 1)
                from themes.live_backdrop import DRAG_PAD_PX
                drag_img = mgr._drag_snapshot[0]
                self.assertEqual((drag_img.width(), drag_img.height()), (400 + 2 * DRAG_PAD_PX, 200 + 2 * DRAG_PAD_PX))

                canvas = QImage(120, 80, QImage.Format_ARGB32_Premultiplied)
                path = QPainterPath()
                path.addRoundedRect(QRectF(0, 0, 120, 80), 16, 16)

                with patch("themes.live_backdrop.get_window_phys_rect", return_value=(20, 40, 120, 80)):
                    p = QPainter(canvas)
                    lum_left = mgr.paint_for_widget(p, w, path)
                    p.end()

                with patch("themes.live_backdrop.get_window_phys_rect", return_value=(260, 40, 120, 80)):
                    lum_steps = []
                    for _ in range(12):
                        p = QPainter(canvas)
                        lum_steps.append(mgr.paint_for_widget(p, w, path))
                        p.end()

                self.assertEqual(calls["n"], 1)
                self.assertIsNotNone(lum_left)
                self.assertLess(lum_left, 80.0)
                # 亮暗切换时应平滑过渡，不应一帧硬跳
                self.assertLess(lum_left, lum_steps[0])
                self.assertLess(lum_steps[0], lum_steps[1])
                self.assertGreater(lum_steps[-1], 180.0)
                mgr.end_drag()
                self.assertFalse(mgr.is_dragging)
        finally:
            mgr.shutdown()
            w.close()

    def test_atomic_render_and_move_updates_hwnd_position_atomically(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QWidget
        from themes.live_backdrop import get_window_phys_rect

        mgr = LiveBackdropManager()
        w = QWidget()
        w.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool)
        w.setAttribute(Qt.WA_TranslucentBackground)
        w.setGeometry(180, 160, 160, 60)
        w.show()
        _APP.processEvents()

        old_rect = get_window_phys_rect(int(w.winId()))
        self.assertIsNotNone(old_rect)
        tx, ty = old_rect[0] + 40, old_rect[1] + 25

        try:
            with patch("themes.live_backdrop._virtual_screen_rect", return_value=(0, 0, 800, 600)), \
                 patch("themes.live_backdrop.capture_screen_bgra",
                       return_value=bytes((0x99, 0x66, 0x33, 0xFF)) * (800 * 600)):
                mgr.register(w)
                mgr._enabled = True
                mgr.begin_drag()
                ok = mgr.atomic_render_and_move(w, tx, ty)
                self.assertTrue(ok)
                new_rect = get_window_phys_rect(int(w.winId()))
                self.assertEqual(new_rect[:2], (tx, ty))
                mgr.end_drag()
                self.assertEqual(len(mgr._drag_surfaces), 0)
        finally:
            mgr.shutdown()
            w.close()

    def test_atomic_drag_prebakes_overlay_layers_and_reuses_cache(self):
        from unittest.mock import patch
        from themes.live_backdrop import SHARED_LIVE_BACKDROP, get_window_phys_rect
        from widget import QuotaWidget

        w = QuotaWidget(enable_tray=False, enable_live_backdrop=False)
        w.set_theme("clear_glass")
        w.show()
        w._expand()
        _APP.processEvents()

        old_rect = get_window_phys_rect(int(w.popup.winId()))
        self.assertIsNotNone(old_rect)
        try:
            with patch("themes.live_backdrop._virtual_screen_rect", return_value=(0, 0, 1200, 900)), \
                 patch("themes.live_backdrop.capture_screen_bgra",
                       return_value=bytes((0xCC, 0x99, 0x55, 0xFF)) * (1200 * 900)):
                SHARED_LIVE_BACKDROP.register(w.popup)
                SHARED_LIVE_BACKDROP._enabled = True
                SHARED_LIVE_BACKDROP.begin_drag()
                ok1 = SHARED_LIVE_BACKDROP.atomic_render_and_move(
                    w.popup,
                    old_rect[0] + 20,
                    old_rect[1] + 15,
                    shell_rect=w.popup.shell_rect(),
                    radius=w.theme.panel_radius,
                )
                self.assertTrue(ok1)
                self.assertIn(id(w.popup), SHARED_LIVE_BACKDROP._drag_layers)
                first_layers = SHARED_LIVE_BACKDROP._drag_layers[id(w.popup)]
                ok2 = SHARED_LIVE_BACKDROP.atomic_render_and_move(
                    w.popup,
                    old_rect[0] + 45,
                    old_rect[1] + 30,
                    shell_rect=w.popup.shell_rect(),
                    radius=w.theme.panel_radius,
                )
                self.assertTrue(ok2)
                second_layers = SHARED_LIVE_BACKDROP._drag_layers[id(w.popup)]
                self.assertIs(first_layers[0], second_layers[0])
                self.assertIs(first_layers[1], second_layers[1])
                SHARED_LIVE_BACKDROP.end_drag()
                self.assertEqual(len(SHARED_LIVE_BACKDROP._drag_layers), 0)
        finally:
            SHARED_LIVE_BACKDROP.unregister(w.popup)
            SHARED_LIVE_BACKDROP.shutdown()
            w.close()

    def test_merged_capture_uses_single_bitblt_for_two_widgets(self):
        import time
        from unittest.mock import patch
        from PySide6.QtWidgets import QWidget

        mgr = LiveBackdropManager()
        w1 = QWidget()
        w2 = QWidget()
        for w, geo in ((w1, (100, 100, 140, 40)), (w2, (100, 150, 200, 120))):
            w.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool)
            w.setAttribute(Qt.WA_TranslucentBackground)
            w.setGeometry(*geo)
            w.show()
        _APP.processEvents()

        calls = {"n": 0}

        def fake_capture(_x, _y, cw, ch):
            calls["n"] += 1
            return bytes((0x99, 0x66, 0x33, 0xFF)) * (cw * ch)

        try:
            with patch("themes.live_backdrop.capture_screen_bgra", side_effect=fake_capture):
                mgr.register(w1)
                mgr.register(w2)
                mgr.set_enabled(True)
                deadline = time.monotonic() + 1.5
                while (id(w1) not in mgr._frames or id(w2) not in mgr._frames) and time.monotonic() < deadline:
                    _APP.processEvents()
                    time.sleep(0.02)
            self.assertIn(id(w1), mgr._frames)
            self.assertIn(id(w2), mgr._frames)
            self.assertFalse(mgr._frames[id(w1)][0].isNull())
            self.assertFalse(mgr._frames[id(w2)][0].isNull())
            self.assertEqual(calls["n"], 1)
        finally:
            mgr.shutdown()
            w1.close()
            w2.close()


class TestIconsAndPrimitives(unittest.TestCase):
    def test_all_vector_primitives_render_without_error(self):
        pools = [
            _sample_pool("codex", "ok", 62, 88, 50),
            _sample_pool("gemini", "ok", 80, 94, 65),
            _sample_pool("claude", "burst", 46, 8, 47),
        ]
        canvas = QImage(320, 80, QImage.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.transparent)
        p = QPainter(canvas)
        p.setRenderHint(QPainter.Antialiasing)
        for idx, pid in enumerate(("codex", "gemini", "claude", "future")):
            draw_model_icon(p, QRectF(idx * 20, 4, 16, 16), pid)
            draw_model_icon(p, QRectF(idx * 20, 24, 16, 16), pid, mono_color=QColor("#161616"))
        draw_warning_icon(p, QRectF(90, 4, 16, 16), QColor("#FFC24A"))
        draw_chevron(p, QRectF(110, 4, 12, 12), False, QColor("#ffffff"))
        draw_chevron(p, QRectF(126, 4, 12, 12), True, QColor("#ffffff"))
        draw_activity_rings(p, QRectF(150, 4, 48, 48), pools, stroke_width=4.5, gap=1.5)
        draw_dot_matrix(p, QRectF(210, 10, 60, 20), pools)
        draw_instrument_scale(p, QRectF(10, 48, 280, 22), pools[2])
        p.end()
        self.assertGreater(canvas.pixelColor(150 + 24, 4 + 2).alpha(), 0)


if __name__ == "__main__":
    unittest.main()
