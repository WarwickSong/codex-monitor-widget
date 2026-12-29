"""PySide6 多额度池悬浮窗：三套可切换外观（深色玻璃 / 透明玻璃 / 精密仪器）。"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import statistics
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QActionGroup,
    QColor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from config import DEFAULT_THEME, EXPAND_MS, PANEL_W, POLL_INTERVAL_SEC, USAGE_PAGE
from history import append_sample, load_multi_pool_trend, load_samples, load_settings, save_settings
from pools import PoolSnapshot
from themes import THEME_LABELS, THEME_ORDER, Theme, get_theme, pool_color
from themes.base import parse_color
from themes.icons import (
    draw_activity_rings,
    draw_chevron,
    draw_dot_matrix,
    draw_instrument_scale,
    draw_model_icon,
    draw_warning_icon,
)
from themes.live_backdrop import (
    SHARED_LIVE_BACKDROP,
    get_cursor_phys_pos,
    get_monitor_work_phys_rect,
    get_window_phys_rect,
)
from tokens import fmt_tok
from usage import UsageSnapshot
from viewmodel import PoolTelemetry, PoolView, QuotaStore, WidgetViewModel, build_trend_series

APP_ICON = Path(__file__).resolve().parent / "assets" / "icon.ico"

_WM_DISPLAYCHANGE = 0x007E
_WM_POWERBROADCAST = 0x0218
_WM_DPICHANGED = 0x02E0
_PBT_RESUME_EVENTS = (0x0007, 0x0012)


class _WinMSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wt.HWND),
        ("message", wt.UINT),
        ("wParam", wt.WPARAM),
        ("lParam", wt.LPARAM),
        ("time", wt.DWORD),
        ("pt", wt.POINT),
    ]


def _win_dpi_mismatch(widget: QWidget) -> bool:
    """检测窗口逻辑缩放与 Win32 实际 DPI/物理像素尺寸是否失配（睡眠唤醒后常见于 Qt6 Tool 窗）。"""
    try:
        if not widget.isVisible() or widget.width() <= 2 or widget.height() <= 2:
            return False
        hwnd = int(widget.winId())
        if not hwnd:
            return False
        dpi = int(ctypes.windll.user32.GetDpiForWindow(ctypes.c_void_p(hwnd)))
        if dpi <= 0:
            return False
        expected_scale = dpi / 96.0
        rect = get_window_phys_rect(hwnd)
        if rect is None:
            return False
        phys_w, phys_h = rect[2], rect[3]
        dpr = widget.devicePixelRatioF()
        exp_w = widget.width() * expected_scale
        exp_h = widget.height() * expected_scale
        return abs(dpr - expected_scale) > 0.05 or abs(phys_w - exp_w) > 8.0 or abs(phys_h - exp_h) > 8.0
    except Exception:
        return False


def _fmt_days(val: Optional[float]) -> str:
    if val is None:
        return "--"
    if val >= 99.0:
        return "∞"
    return f"{val:.1f}"


def _make_font(theme: Theme, px: int, bold: bool = False) -> QFont:
    f = QFont()
    f.setFamilies(list(theme.font_families))
    f.setPixelSize(px)
    f.setWeight(QFont.DemiBold if bold else QFont.Normal)
    return f


def _text_w(theme: Theme, text: str, px: int, bold: bool = False) -> int:
    return QFontMetrics(_make_font(theme, px, bold)).horizontalAdvance(text)


class PinButton(QWidget):
    """小窗右侧置顶图钉：默认隐藏，鼠标移到小窗上时显示。"""

    toggled = Signal(bool)

    def __init__(self, pinned: bool, theme: Theme) -> None:
        super().__init__()
        self.setFixedSize(20, 20)
        self.setCursor(Qt.PointingHandCursor)
        self._pinned = pinned
        self._theme = theme
        self._hover = False
        self._pressed = False
        self._sync_tooltip()

    def set_theme(self, theme: Theme) -> None:
        self._theme = theme
        self.update()

    def set_pinned(self, pinned: bool) -> None:
        self._pinned = pinned
        self._sync_tooltip()
        self.update()

    def _sync_tooltip(self) -> None:
        self.setToolTip("取消置顶" if self._pinned else "窗口置顶")

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()

    def leaveEvent(self, event) -> None:
        self._hover = False
        self._pressed = False
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._pressed = True
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self._pressed:
            self._pressed = False
            if self.rect().contains(event.position().toPoint()):
                self._pinned = not self._pinned
                self._sync_tooltip()
                self.update()
                self.toggled.emit(self._pinned)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        active = parse_color(self._theme.pin_active)
        inactive = parse_color(self._theme.pin_inactive)
        color = active if self._pinned else inactive
        if self._hover or self._pinned:
            bg = parse_color(active if self._pinned else self._theme.text_main)
            bg.setAlpha(36 if self._pinned else 24)
            p.setPen(Qt.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(QRectF(1.0, 1.0, 18.0, 18.0), 6.0, 6.0)
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawRoundedRect(QRectF(5.5, 4.0, 9.0, 4.8), 1.6, 1.6)
        p.drawRoundedRect(QRectF(8.5, 8.2, 3.0, 2.4), 1.0, 1.0)
        pen = QPen(color, 1.4)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(10.0, 10.2), QPointF(10.0, 15.0))


class Sparkline(QWidget):
    """1% 等价 token 趋势折线：细线 + 渐变面积 + 中位虚线 + 周分界。"""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._vals: list[float] = []
        self._wins: list = []
        self._line_color = QColor("#34D961")
        self._median_color = QColor(255, 255, 255, 72)
        self._fill_area = True

    def configure(self, series: list, line_color: str, median_color: str, fill_area: bool) -> None:
        self._vals = [float(x.get("v", 0)) for x in series]
        self._wins = [x.get("w") for x in series]
        self._line_color = parse_color(line_color)
        self._median_color = parse_color(median_color)
        self._fill_area = fill_area
        self.setVisible(len(self._vals) >= 2)
        self.update()

    def paintEvent(self, event) -> None:
        if len(self._vals) < 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(2.0, 3.0, max(1.0, self.width() - 4.0), max(1.0, self.height() - 6.0))
        vals = self._vals
        vmin, vmax = min(vals), max(vals)
        if vmax <= vmin:
            vmax = vmin + 1.0

        def y_of(v: float) -> float:
            return r.bottom() - (v - vmin) / (vmax - vmin) * r.height()

        med = statistics.median(vals)
        p.setPen(QPen(self._median_color, 1.0, Qt.DashLine))
        p.drawLine(QPointF(r.left(), y_of(med)), QPointF(r.right(), y_of(med)))

        div_col = QColor(self._median_color)
        div_col.setAlpha(max(24, div_col.alpha() // 2))
        p.setPen(QPen(div_col, 1.0, Qt.DotLine))
        n = len(vals)
        for i in range(1, n):
            if self._wins[i] != self._wins[i - 1]:
                x = r.left() + i / (n - 1) * r.width()
                p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))

        path = QPainterPath()
        for i, v in enumerate(vals):
            x = r.left() + i / (n - 1) * r.width()
            pt = QPointF(x, y_of(v))
            if i == 0:
                path.moveTo(pt)
            else:
                path.lineTo(pt)

        if self._fill_area:
            area = QPainterPath(path)
            area.lineTo(r.right(), r.bottom())
            area.lineTo(r.left(), r.bottom())
            area.closeSubpath()
            grad = QLinearGradient(0.0, r.top(), 0.0, r.bottom())
            top = QColor(self._line_color)
            top.setAlpha(56)
            bot = QColor(self._line_color)
            bot.setAlpha(0)
            grad.setColorAt(0.0, top)
            grad.setColorAt(1.0, bot)
            p.fillPath(area, grad)

        pen = QPen(self._line_color, 1.6)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.drawPath(path)

        p.setPen(Qt.NoPen)
        p.setBrush(self._line_color)
        p.drawEllipse(QPointF(r.right(), y_of(vals[-1])), 2.3, 2.3)


class MultiPoolTrendWidget(QWidget):
    """底部常驻三池余量重叠走势图（0%–100%），左键点击在 24小时 与 7天 间切换。"""

    _LEGEND = (
        ("codex", "Codex"),
        ("gemini", "Gemini"),
        ("claude", "Opus"),
    )

    def __init__(self, owner: "QuotaWidget") -> None:
        super().__init__()
        self._owner = owner
        self.setFixedHeight(78)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("点击切换 24小时 / 7天 余量走势")
        saved_range = load_settings().get("trend_range", "24h")
        self.range_key: str = saved_range if saved_range in ("24h", "7d") else "24h"
        self._hovered = False
        self._series: Dict[str, List[Tuple[float, float]]] = {}
        self._now_ts: float = time.time()
        self._span_sec: float = self.span_seconds()

    def span_seconds(self) -> float:
        return 86400.0 if self.range_key == "24h" else 7.0 * 86400.0

    def history_days(self) -> float:
        return 1.08 if self.range_key == "24h" else 7.08

    def toggle_range(self) -> None:
        self.range_key = "7d" if self.range_key == "24h" else "24h"
        settings = load_settings()
        settings["trend_range"] = self.range_key
        save_settings(settings)
        self._owner.refresh_trend_only()

    def update_trend(
        self,
        vm: WidgetViewModel,
        raw_trend: Dict[str, List[Tuple[float, float]]],
        now: Optional[float] = None,
    ) -> None:
        self._now_ts = time.time() if now is None else now
        self._span_sec = self.span_seconds()
        self._series = build_trend_series(vm, raw_trend, span_sec=self._span_sec, now=self._now_ts)
        self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.toggle_range()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    @staticmethod
    def _line_style(theme: Theme, pool_id: str) -> Tuple[QColor, Qt.PenStyle, float]:
        if theme.is_instrument:
            if pool_id == "codex":
                return QColor("#161616"), Qt.SolidLine, 1.65
            if pool_id == "gemini":
                return QColor("#3D5A80"), Qt.DashLine, 1.55
            return QColor("#FF4F00"), Qt.SolidLine, 1.6
        return parse_color(pool_color(pool_id)), Qt.SolidLine, 1.6

    def paintEvent(self, event) -> None:
        th = self._owner.theme
        p = QPainter(self)
        if self._owner.view_model.is_stale:
            p.setOpacity(0.55)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        w = float(self.width())
        h = float(self.height())
        card_rect = QRectF(0.5, 0.5, max(1.0, w - 1.0), max(1.0, h - 1.0))

        # 卡片底座
        card_path = QPainterPath()
        card_path.addRoundedRect(card_rect, th.row_radius, th.row_radius)
        if th.is_instrument:
            p.fillPath(card_path, QColor("#DDD9D0" if self._hovered else "#E4E1D9"))
            p.setPen(QPen(QColor("#CFCBC2"), 1.0))
            p.drawPath(card_path)
        else:
            alpha = (28 if self._hovered else 18) if th.is_clear_glass else (22 if self._hovered else 12)
            p.fillPath(card_path, QColor(255, 255, 255, alpha))
            p.setPen(QPen(QColor(255, 255, 255, 26), 0.75))
            p.drawPath(card_path)

        main_c = parse_color(th.text_main)
        sub_c = parse_color(th.text_sub)
        faint_c = parse_color(th.text_faint)

        # 顶栏：标题 + 三池图例 + 右侧区间切换
        pad_x = 9.0 if th.is_instrument else 11.0
        title = "TREND" if th.is_instrument else "余量走势"
        p.setFont(_make_font(th, 10, bold=th.is_instrument))
        p.setPen(sub_c)
        title_w = float(_text_w(th, title, 10, bold=th.is_instrument))
        p.drawText(QRectF(pad_x, 5.0, title_w + 4.0, 16.0), Qt.AlignVCenter | Qt.AlignLeft, title)

        badge_txt = (
            ("24H ▾" if self.range_key == "24h" else "7D ▾")
            if th.is_instrument
            else ("24小时 ▾" if self.range_key == "24h" else "7天 ▾")
        )
        p.setFont(_make_font(th, 10, bold=self._hovered))
        badge_w = float(_text_w(th, badge_txt, 10, bold=self._hovered))
        p.setPen(main_c if self._hovered else sub_c)
        p.drawText(
            QRectF(w - pad_x - badge_w - 4.0, 5.0, badge_w + 4.0, 16.0),
            Qt.AlignVCenter | Qt.AlignRight,
            badge_txt,
        )

        # 中间三池图例
        lx = pad_x + title_w + 10.0
        max_lx = w - pad_x - badge_w - 8.0
        p.setFont(_make_font(th, 10))
        for pid, lbl in self._LEGEND:
            col, pen_style, _lw = self._line_style(th, pid)
            lbl_w = float(_text_w(th, lbl, 10))
            if lx + 11.0 + lbl_w > max_lx:
                break
            sw_pen = QPen(col, 1.7, pen_style)
            sw_pen.setCapStyle(Qt.RoundCap)
            p.setPen(sw_pen)
            p.drawLine(QPointF(lx, 13.0), QPointF(lx + 8.5, 13.0))
            p.setPen(sub_c)
            p.drawText(QRectF(lx + 11.0, 5.0, lbl_w + 3.0, 16.0), Qt.AlignVCenter | Qt.AlignLeft, lbl)
            lx += 11.0 + lbl_w + 7.5

        # 绘图区（0%..100%）
        r = QRectF(pad_x + 22.0, 26.0, max(12.0, w - 2.0 * pad_x - 24.0), 42.0)
        p.setFont(_make_font(th, 9))
        grid_base = parse_color(th.divider_color)
        for pct, style in ((100.0, Qt.SolidLine), (50.0, Qt.DotLine), (0.0, Qt.SolidLine)):
            yy = r.bottom() - (pct / 100.0) * r.height()
            gc = QColor(grid_base)
            gc.setAlpha(110 if th.is_instrument else 34)
            p.setPen(QPen(gc, 1.0, style))
            p.drawLine(QPointF(r.left(), yy), QPointF(r.right(), yy))
            p.setPen(faint_c)
            p.drawText(
                QRectF(pad_x - 1.0, yy - 6.0, 20.0, 12.0),
                Qt.AlignVCenter | Qt.AlignRight,
                f"{int(pct)}",
            )

        t0 = self._now_ts - max(60.0, self._span_sec)
        span = max(60.0, self._span_sec)

        def x_of(ts: float) -> float:
            frac = max(0.0, min(1.0, (ts - t0) / span))
            return r.left() + frac * r.width()

        def y_of(val: float) -> float:
            clamped = max(0.0, min(100.0, val))
            return r.bottom() - (clamped / 100.0) * r.height()

        for pid, _lbl in self._LEGEND:
            pts = self._series.get(pid) or []
            if not pts:
                continue
            col, pen_style, lw = self._line_style(th, pid)
            if len(pts) == 1:
                px = x_of(pts[0][0])
                py = y_of(pts[0][1])
                lead_col = QColor(col)
                lead_col.setAlpha(120)
                p.setPen(QPen(lead_col, 1.2, Qt.DotLine))
                p.drawLine(QPointF(max(r.left(), px - 12.0), py), QPointF(px, py))
                p.setPen(Qt.NoPen)
                p.setBrush(col)
                p.drawEllipse(QPointF(px, py), 2.3, 2.3)
                continue

            path = QPainterPath()
            for idx, (ts, val) in enumerate(pts):
                pt = QPointF(x_of(ts), y_of(val))
                if idx == 0:
                    path.moveTo(pt)
                else:
                    path.lineTo(pt)
            pen = QPen(col, lw, pen_style)
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)

            last_pt = QPointF(x_of(pts[-1][0]), y_of(pts[-1][1]))
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawEllipse(last_pt, 2.2, 2.2)


class ScaleCanvas(QWidget):
    """精密仪器主题内的单行水平刻度尺组件。"""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(22)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._pool: Optional[PoolView] = None
        self._dim = False

    def set_pool(self, pool: PoolView, dim: bool) -> None:
        self._pool = pool
        self._dim = dim
        self.update()

    def paintEvent(self, event) -> None:
        if self._pool is None:
            return
        p = QPainter(self)
        draw_instrument_scale(p, QRectF(0.0, 0.0, float(self.width()), float(self.height())),
                              self._pool, dim_all=self._dim)


class PoolSummaryCanvas(QWidget):
    """池子行的上半部分（图标、名称、周%、续航、剩余等价 token、5h%、tok/s、展开箭头）。"""

    def __init__(self, owner: "PoolRowWidget") -> None:
        super().__init__()
        self._owner = owner
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def paintEvent(self, event) -> None:
        pv = self._owner.pool
        th = self._owner.theme
        if pv is None:
            return
        p = QPainter(self)
        if self._owner.global_stale:
            p.setOpacity(0.55)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        w = float(self.width())
        global_stale = self._owner.global_stale
        alert = (not global_stale) and pv.status in ("burst", "fast")
        warn = (not global_stale) and pv.status == "tight"

        main_c = parse_color(th.text_main)
        sub_c = parse_color(th.text_sub)
        faint_c = parse_color(th.text_faint)
        red_c = parse_color(th.accent_red)
        warn_c = parse_color(th.accent_warn)

        if pv.status == "unavail":
            mono = th.icon_mono_color(False)
            draw_model_icon(p, QRectF(0.0, 3.0, 15.0, 15.0), pv.pool_id, mono_color=mono)
            p.setFont(_make_font(th, 12 if th.is_instrument else 13, bold=True))
            p.setPen(main_c)
            name = pv.label.upper() if th.is_instrument else pv.label
            p.drawText(QRectF(22.0, 0.0, 120.0, 21.0), Qt.AlignVCenter | Qt.AlignLeft, name)
            p.setFont(_make_font(th, 11))
            p.setPen(sub_c)
            p.drawText(QRectF(120.0, 0.0, max(10.0, w - 120.0), 21.0),
                       Qt.AlignVCenter | Qt.AlignRight, pv.error or "暂不可用")
            return

        if th.is_instrument:
            mono = th.icon_mono_color(alert, warn=warn)
            draw_model_icon(p, QRectF(0.0, 5.0, 14.0, 14.0), pv.pool_id, mono_color=mono)
            p.setFont(_make_font(th, 12))
            p.setPen(main_c)
            p.drawText(QRectF(21.0, 2.0, w - 90.0, 20.0),
                       Qt.AlignVCenter | Qt.AlignLeft, pv.label.upper())
            pct_str = f"{round(pv.weekly_remain_pct):02d}"
            pct_c = red_c if (not global_stale and pv.status == "fast") else (warn_c if warn else main_c)
            p.setFont(_make_font(th, 12))
            p.setPen(sub_c)
            p.drawText(QRectF(w - 14.0, 5.0, 14.0, 17.0), Qt.AlignBottom | Qt.AlignRight, "%")
            p.setFont(_make_font(th, 22, bold=True))
            p.setPen(pct_c)
            p.drawText(QRectF(w - 90.0, 0.0, 74.0, 24.0), Qt.AlignBottom | Qt.AlignRight, pct_str)
            return

        # 玻璃主题三行紧凑排版
        draw_model_icon(p, QRectF(0.0, 3.0, 15.0, 15.0), pv.pool_id)
        p.setFont(_make_font(th, 13, bold=True))
        p.setPen(main_c)
        p.drawText(QRectF(22.0, 0.0, w - 82.0, 21.0), Qt.AlignVCenter | Qt.AlignLeft, pv.label)

        pct_txt = f"{round(pv.weekly_remain_pct)}%"
        p.setFont(_make_font(th, 16, bold=True))
        p.setPen(red_c if (not global_stale and pv.status == "fast") else (warn_c if warn else main_c))
        p.drawText(QRectF(w - 72.0, -1.0, 72.0, 22.0), Qt.AlignVCenter | Qt.AlignRight, pct_txt)

        # 第 2 行：可撑 / 重置 + 剩 ≈ 万
        runway_txt = f"可撑 {_fmt_days(pv.runway_days)} 天 · 重置 {_fmt_days(pv.reset_weekly_days)} 天"
        p.setFont(_make_font(th, 11))
        p.setPen(red_c if (not global_stale and pv.status == "fast") else (warn_c if warn else sub_c))
        p.drawText(QRectF(0.0, 25.0, w - 88.0, 17.0), Qt.AlignVCenter | Qt.AlignLeft, runway_txt)

        rem_txt = f"剩 ≈ {fmt_tok(pv.remain_equiv_tokens)}" if pv.remain_equiv_tokens else "校准中"
        p.setFont(_make_font(th, 11, bold=bool(pv.remain_equiv_tokens)))
        p.setPen(main_c if pv.remain_equiv_tokens else faint_c)
        p.drawText(QRectF(w - 92.0, 25.0, 92.0, 17.0), Qt.AlignVCenter | Qt.AlignRight, rem_txt)

        # 第 3 行：5h + 模型名 tok/s + 展开箭头
        tel = pv.telemetry
        if pv.status == "burst" and pv.five_hour_remain_pct is not None:
            l3 = f"5h {round(pv.five_hour_remain_pct)}%"
            if pv.reset_5h_text:
                l3 += f" · {pv.reset_5h_text}后恢复"
            p.setPen(sub_c if global_stale else red_c)
        else:
            parts = []
            if pv.five_hour_remain_pct is not None:
                parts.append(f"5h {round(pv.five_hour_remain_pct)}%")
            if tel.speed:
                m_prefix = f"{tel.model_name} " if tel.model_name else ""
                parts.append(f"{m_prefix}{tel.speed:.0f} tok/s")
            l3 = " · ".join(parts) if parts else "等待更多数据"
            p.setPen(sub_c)
        p.setFont(_make_font(th, 11))
        p.drawText(QRectF(0.0, 44.0, w - 18.0, 16.0), Qt.AlignVCenter | Qt.AlignLeft, l3)
        draw_chevron(p, QRectF(w - 13.0, 46.0, 12.0, 12.0), self._owner.expanded, sub_c)


class InstrumentSubCanvas(QWidget):
    """精密仪器主题刻度尺下方的两行数值（撑/重置 + 剩≈万；5H + MODEL TOK/S + 箭头）。"""

    def __init__(self, owner: "PoolRowWidget") -> None:
        super().__init__()
        self._owner = owner
        self.setFixedHeight(34)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def paintEvent(self, event) -> None:
        pv = self._owner.pool
        th = self._owner.theme
        if pv is None or pv.status == "unavail":
            return
        p = QPainter(self)
        if self._owner.global_stale:
            p.setOpacity(0.55)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        w = float(self.width())
        global_stale = self._owner.global_stale
        warn = (not global_stale) and pv.status == "tight"
        main_c = QColor(th.text_main)
        sub_c = QColor(th.text_sub)
        red_c = QColor(th.accent_red)
        warn_c = QColor(th.accent_warn)

        p.setFont(_make_font(th, 11))
        p.setPen(red_c if (not global_stale and pv.status == "fast") else (warn_c if warn else sub_c))
        p.drawText(
            QRectF(0.0, 0.0, w - 82.0, 16.0),
            Qt.AlignVCenter | Qt.AlignLeft,
            f"撑 {_fmt_days(pv.runway_days)}D · 重置 {_fmt_days(pv.reset_weekly_days)}D",
        )
        rem_txt = f"≈{fmt_tok(pv.remain_equiv_tokens)}" if pv.remain_equiv_tokens else "校准中"
        p.setPen(main_c if pv.remain_equiv_tokens else sub_c)
        p.drawText(QRectF(w - 84.0, 0.0, 84.0, 16.0), Qt.AlignVCenter | Qt.AlignRight, rem_txt)

        tel = pv.telemetry
        h_alert = (not global_stale) and (pv.five_hour_remain_pct is not None and pv.five_hour_remain_pct < 20.0)
        if pv.status == "burst" and pv.five_hour_remain_pct is not None:
            l3 = f"5H {round(pv.five_hour_remain_pct):02d}"
            if pv.reset_5h_text:
                l3 += f" · {pv.reset_5h_text.replace(' 分钟', 'M').replace(' 小时', 'H')} 后恢复"
        else:
            parts = []
            if pv.five_hour_remain_pct is not None:
                parts.append(f"5H {round(pv.five_hour_remain_pct):02d}")
            if tel.speed:
                m_prefix = f"{tel.model_name.upper()} " if tel.model_name else ""
                parts.append(f"{m_prefix}{tel.speed:.0f} TOK/S")
            l3 = " · ".join(parts) if parts else "--"
        p.setPen(red_c if h_alert else sub_c)
        p.drawText(QRectF(0.0, 17.0, w - 18.0, 16.0), Qt.AlignVCenter | Qt.AlignLeft, l3)
        draw_chevron(p, QRectF(w - 13.0, 19.0, 12.0, 12.0), self._owner.expanded, sub_c)


class PoolRowWidget(QWidget):
    """单个额度池行：默认紧凑汇总，左键点击展开/收起详情。"""

    clicked = Signal(str)

    def __init__(self, pool_id: str, theme: Theme) -> None:
        super().__init__()
        self.pool_id = pool_id
        self.pool: Optional[PoolView] = None
        self.theme: Theme = theme
        self.expanded: bool = False
        self.global_stale: bool = False
        self._hovered: bool = False
        self.setCursor(Qt.PointingHandCursor)

        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(11, 9, 11, 9)
        self._lay.setSpacing(4)

        self._summary = PoolSummaryCanvas(self)
        self._summary.setFixedHeight(61)
        self._lay.addWidget(self._summary)

        self._scale = ScaleCanvas()
        self._inst_sub = InstrumentSubCanvas(self)
        self._lay.addWidget(self._scale)
        self._lay.addWidget(self._inst_sub)

        # 展开详情抽屉
        self._detail = QWidget()
        self._detail.setAttribute(Qt.WA_TransparentForMouseEvents)
        dl = QVBoxLayout(self._detail)
        dl.setContentsMargins(0, 8, 0, 2)
        dl.setSpacing(6)

        self._eq_hdr = QHBoxLayout()
        self._eq_hdr.setSpacing(6)
        self._eq_k = QLabel("1% ≈ token（不含缓存）")
        self._eq_v = QLabel("")
        self._eq_v.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._eq_hdr.addWidget(self._eq_k)
        self._eq_hdr.addStretch(1)
        self._eq_hdr.addWidget(self._eq_v)
        dl.addLayout(self._eq_hdr)

        self._spark = Sparkline()
        dl.addWidget(self._spark)

        self._kv_labels: list[tuple[QLabel, QLabel]] = []
        for title in ("只在工作日用", "每天都用", "缓存命中", "本周新输入 / 输出"):
            r = QHBoxLayout()
            r.setSpacing(6)
            k = QLabel(title)
            v = QLabel("--")
            v.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            r.addWidget(k)
            r.addStretch(1)
            r.addWidget(v)
            dl.addLayout(r)
            self._kv_labels.append((k, v))

        self._note_lbl = QLabel("")
        self._note_lbl.setWordWrap(True)
        dl.addWidget(self._note_lbl)

        self._lay.addWidget(self._detail)
        self._detail.hide()

    def update_state(self, pv: PoolView, theme: Theme, expanded: bool, global_stale: bool) -> None:
        self.pool = pv
        self.theme = theme
        self.global_stale = global_stale
        self.expanded = expanded and pv.status != "unavail"

        if pv.status == "unavail":
            self.setCursor(Qt.ArrowCursor)
            self._lay.setContentsMargins(11, 7, 11, 7)
            self._summary.setFixedHeight(22)
            self._scale.hide()
            self._inst_sub.hide()
            self._detail.hide()
            self._summary.update()
            return

        self.setCursor(Qt.PointingHandCursor)
        if theme.is_instrument:
            self._lay.setContentsMargins(8, 7, 8, 7)
            self._summary.setFixedHeight(24)
            self._scale.show()
            self._scale.set_pool(pv, dim=global_stale)
            self._inst_sub.show()
            self._inst_sub.update()
        else:
            self._lay.setContentsMargins(12, 9, 12, 9)
            self._summary.setFixedHeight(61)
            self._scale.hide()
            self._inst_sub.hide()

        self._summary.update()

        if not self.expanded:
            self._detail.hide()
            return

        tel = pv.telemetry
        f_txt = _make_font(theme, 11)
        f_val = _make_font(theme, 11, bold=False)
        for lbl in (self._eq_k, self._eq_v, self._note_lbl):
            lbl.setFont(f_txt)
        self._eq_k.setStyleSheet(f"color: {theme.text_sub};")
        self._eq_v.setStyleSheet(f"color: {theme.text_main};")
        self._eq_k.setText("1% ≈ 净 TOKEN" if theme.is_instrument else "1% ≈ token（不含缓存）")

        if tel.per_pct_med or tel.per_pct_last:
            parts = []
            if tel.per_pct_med:
                parts.append(f"中位 {fmt_tok(tel.per_pct_med)}")
            if tel.per_pct_last:
                parts.append(f"最近 {fmt_tok(tel.per_pct_last)}")
            self._eq_v.setText(" · ".join(parts))
        elif tel.calibrating_tokens > 0:
            self._eq_v.setText(f"校准中 · 已记 {fmt_tok(tel.calibrating_tokens)}")
        else:
            self._eq_v.setText("校准中")

        line_col = theme.text_main if theme.is_instrument else pool_color(pv.pool_id)
        self._spark.configure(
            tel.eq_series,
            line_color=line_col,
            median_color=theme.spark_median_color,
            fill_area=not theme.is_instrument,
        )

        wd_txt = (
            f"可撑 {_fmt_days(pv.wd_runway_days)} / 剩 {_fmt_days(pv.wd_remaining_days)} 个工作日"
            if pv.wd_runway_days is not None
            else "--"
        )
        ed_txt = (
            f"可撑 {_fmt_days(pv.runway_days)} / 剩 {_fmt_days(pv.reset_weekly_days)} 天"
            if pv.runway_days is not None
            else "--"
        )
        if tel.hit_rate is not None:
            hit_txt = (
                f"{tel.hit_rate * 100:.0f}%（{fmt_tok(tel.cached_t)}）"
                if tel.cached_t > 0
                else f"{tel.hit_rate * 100:.0f}%"
            )
        else:
            hit_txt = "--"
        io_txt = f"{fmt_tok(tel.in_t)} / {fmt_tok(tel.out_t)}" if (tel.in_t or tel.out_t) else "--"
        for (k_lbl, v_lbl), val in zip(self._kv_labels, (wd_txt, ed_txt, hit_txt, io_txt)):
            k_lbl.setFont(f_txt)
            v_lbl.setFont(f_val)
            k_lbl.setStyleSheet(f"color: {theme.text_sub};")
            v_lbl.setStyleSheet(f"color: {theme.text_main};")
            v_lbl.setText(val)

        if pv.shared_note:
            self._note_lbl.setText(f"注：{pv.shared_note}")
            self._note_lbl.setStyleSheet(f"color: {theme.text_faint};")
            self._note_lbl.show()
        else:
            self._note_lbl.hide()

        self._detail.show()

    def detail_text_for_test(self) -> str:
        texts = [self._eq_k.text(), self._eq_v.text(), self._note_lbl.text()]
        for k, v in self._kv_labels:
            texts.extend((k.text(), v.text()))
        return " | ".join(texts)

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self.pool and self.pool.status != "unavail":
            if self.rect().contains(event.position().toPoint()):
                self.clicked.emit(self.pool_id)
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        if self.pool is None:
            return
        p = QPainter(self)
        if self.global_stale:
            p.setOpacity(0.55)
        alert = (not self.global_stale) and self.pool.status in ("burst", "fast")
        self.theme.paint_row_bg(p, QRectF(0.0, 0.0, float(self.width()), float(self.height())),
                                alert=alert, hovered=self._hovered, expanded=self.expanded)
        if self.expanded and self._detail.isVisible():
            dy = float(self._detail.y()) + 2.0
            p.setPen(QPen(parse_color(self.theme.divider_color), 1.0))
            inset = 12.0 if not self.theme.is_instrument else 8.0
            p.drawLine(QPointF(inset, dy), QPointF(self.width() - inset, dy))


class PanelHeaderCanvas(QWidget):
    """展开面板顶部摘要（玻璃：大三环 + 结论大字；精密仪器：状态行 + 一句结论）。"""

    def __init__(self, owner: "PanelPopup") -> None:
        super().__init__()
        self._owner = owner
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def paintEvent(self, event) -> None:
        vm = self._owner._owner.view_model
        th = self._owner._owner.theme
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        w = float(self.width())
        main_c = parse_color(th.text_main)
        sub_c = parse_color(th.text_sub)
        red_c = parse_color(th.accent_red)
        warn_c = parse_color(th.accent_warn)

        if th.is_instrument:
            p.setFont(_make_font(th, 11))
            p.setPen(sub_c)
            p.drawText(QRectF(0.0, 0.0, 150.0, 18.0), Qt.AlignVCenter | Qt.AlignLeft, "QUOTA · 额度")
            any_alert = vm.is_stale or any(pv.status in ("burst", "fast") for pv in vm.pools)
            any_warn = any(pv.status == "tight" for pv in vm.pools)
            ts_txt = f"{vm.stale_minutes}M 前" if vm.is_stale and vm.stale_minutes else (vm.updated_time_text or "--")
            tw = _text_w(th, ts_txt, 11)
            dot_x = w - tw - 12.0
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#FF4F00") if any_alert else (warn_c if any_warn else QColor("#BDB8AE")))
            p.drawEllipse(QPointF(dot_x, 9.0), 4.0, 4.0)
            p.setPen(QColor("#FF4F00") if vm.is_stale else sub_c)
            p.drawText(QRectF(0.0, 0.0, w, 18.0), Qt.AlignVCenter | Qt.AlignRight, ts_txt)

            if vm.is_stale:
                summary = f"{vm.stale_error or '读取失败'}，下面是上次的数据"
            elif vm.advice and vm.focus:
                summary = f"{vm.focus.short_label}：{vm.advice}"
            elif vm.focus:
                summary = "三个池子都够用"
            else:
                summary = "等待读取额度…"
            p.setFont(_make_font(th, 11))
            p.setPen(main_c if (any_alert or any_warn) else sub_c)
            p.drawText(QRectF(0.0, 22.0, w, 20.0), Qt.AlignVCenter | Qt.AlignLeft, summary)
            return

        # 玻璃主题：84px 活动三环 + 主结论
        draw_activity_rings(p, QRectF(4.0, 6.0, 82.0, 82.0), vm.pools,
                            stroke_width=8.0, gap=2.4, dim_all=vm.is_stale)
        tx = 102.0
        tw = max(40.0, w - tx)

        if vm.is_stale:
            draw_warning_icon(p, QRectF(tx, 10.0, 13.0, 13.0), warn_c)
            label_txt = "额度数据未更新"
            big_txt = f"{vm.stale_minutes} 分钟" if vm.stale_minutes else "已过期"
            big_c = warn_c
            line1 = vm.stale_error or "连接失败"
            line2 = "下面显示的是上次成功读取的数据"
        elif vm.focus is None:
            label_txt = "等待数据"
            big_txt = "--"
            big_c = main_c
            line1 = "正在获取 Codex 与 Antigravity 额度…"
            line2 = ""
        else:
            f = vm.focus
            draw_model_icon(p, QRectF(tx, 10.0, 13.0, 13.0), f.pool_id)
            if f.status == "burst":
                label_txt = f"{f.label} · 5 小时额度"
                big_txt = f"{round(f.five_hour_remain_pct or 0)}%"
                big_c = red_c
                line1 = vm.advice or ""
                line2 = ""
            elif f.status == "fast":
                label_txt = f"{f.label} · 本周剩余"
                big_txt = f"{round(f.weekly_remain_pct or 0)}%"
                big_c = red_c
                line1 = f"可撑 {_fmt_days(f.runway_days)} 天 · {_fmt_days(f.reset_weekly_days)} 天后重置"
                line2 = vm.advice or ""
            elif f.status == "tight":
                label_txt = f"{f.label} · 本周略紧"
                big_txt = f"{round(f.weekly_remain_pct or 0)}%"
                big_c = warn_c
                line1 = f"可撑 {_fmt_days(f.runway_days)} 天 · {_fmt_days(f.reset_weekly_days)} 天后重置"
                line2 = vm.advice or ""
            else:
                label_txt = f"本周最紧：{f.label}"
                big_txt = f"{round(f.weekly_remain_pct or 0)}%"
                big_c = main_c
                line1 = f"可撑 {_fmt_days(f.runway_days)} 天 · {_fmt_days(f.reset_weekly_days)} 天后重置"
                line2 = ""

        label_x = tx + (18.0 if (vm.is_stale or vm.focus is not None) else 0.0)
        p.setFont(_make_font(th, 12))
        p.setPen(sub_c)
        p.drawText(QRectF(label_x, 7.0, max(20.0, w - label_x), 18.0),
                   Qt.AlignVCenter | Qt.AlignLeft, label_txt)

        p.setFont(_make_font(th, 32, bold=True))
        p.setPen(big_c)
        p.drawText(QRectF(tx, 26.0, tw, 36.0), Qt.AlignVCenter | Qt.AlignLeft, big_txt)

        p.setFont(_make_font(th, 11))
        p.setPen(sub_c)
        if line1:
            p.drawText(QRectF(tx, 64.0, tw, 16.0), Qt.AlignVCenter | Qt.AlignLeft, line1)
        if line2:
            p.drawText(QRectF(tx, 80.0, tw, 16.0), Qt.AlignVCenter | Qt.AlignLeft, line2)


class PanelPopup(QWidget):
    """独立展开面板，支持右键切换主题、悬停保持展开与点击单行展开详情。"""

    def __init__(self, owner: "QuotaWidget", flags) -> None:
        super().__init__(None, flags)
        self._owner = owner
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)

        self._outer = QVBoxLayout(self)
        pad = owner.theme.shadow_pad
        self._outer.setContentsMargins(pad + 10, pad + 10, pad + 10, pad + 8)
        self._outer.setSpacing(6)

        self._header = PanelHeaderCanvas(self)
        self._header.setFixedHeight(96)
        self._outer.addWidget(self._header)

        self._rows_container = QWidget()
        self._rows_lay = QVBoxLayout(self._rows_container)
        self._rows_lay.setContentsMargins(0, 0, 0, 0)
        self._rows_lay.setSpacing(3)
        self._outer.addWidget(self._rows_container)

        self.trend_card = MultiPoolTrendWidget(owner)
        self._outer.addWidget(self.trend_card)

        self._footer = QWidget()
        fl = QHBoxLayout(self._footer)
        fl.setContentsMargins(6, 4, 6, 0)
        fl.setSpacing(8)
        self._foot_left = QLabel("")
        self._foot_right = QLabel("右键换风格")
        self._foot_right.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        fl.addWidget(self._foot_left, 1)
        fl.addWidget(self._foot_right, 0)
        self._outer.addWidget(self._footer)

        self._row_widgets: Dict[str, PoolRowWidget] = {}

    def apply_theme(self, theme: Theme) -> None:
        pad = theme.shadow_pad
        if theme.is_instrument:
            self._outer.setContentsMargins(pad + 14, pad + 12, pad + 14, pad + 11)
            self._header.setFixedHeight(44)
            self._rows_lay.setSpacing(4)
        else:
            self._outer.setContentsMargins(pad + 10, pad + 10, pad + 10, pad + 8)
            self._header.setFixedHeight(98)
            self._rows_lay.setSpacing(2)
        self.setFixedWidth(PANEL_W + 2 * pad)
        self.update()

    def _refit_height(self) -> None:
        for rw in self._row_widgets.values():
            lay = rw.layout()
            if lay is not None:
                lay.invalidate()
                lay.activate()
            rw.updateGeometry()
        self._rows_lay.invalidate()
        self._rows_lay.activate()
        self._rows_container.updateGeometry()
        self._outer.invalidate()
        self._outer.activate()
        target_h = self._outer.sizeHint().height()
        if target_h > 0:
            self.resize(self.width(), target_h)

    def sync_view_model(
        self,
        vm: WidgetViewModel,
        theme: Theme,
        open_pool_id: Optional[str],
        raw_trend: Optional[Dict[str, List[Tuple[float, float]]]] = None,
    ) -> None:
        self.apply_theme(theme)

        seen_ids = set()
        for pv in vm.pools:
            seen_ids.add(pv.pool_id)
            rw = self._row_widgets.get(pv.pool_id)
            if rw is None:
                rw = PoolRowWidget(pv.pool_id, theme)
                rw.clicked.connect(self._owner.toggle_row)
                self._row_widgets[pv.pool_id] = rw
                self._rows_lay.addWidget(rw)
            rw.update_state(pv, theme, expanded=(open_pool_id == pv.pool_id), global_stale=vm.is_stale)

        for stale_id in list(self._row_widgets):
            if stale_id not in seen_ids:
                w = self._row_widgets.pop(stale_id)
                self._rows_lay.removeWidget(w)
                w.deleteLater()

        f_foot = _make_font(theme, 11)
        self._foot_left.setFont(f_foot)
        self._foot_right.setFont(f_foot)
        self._foot_right.setStyleSheet(f"color: {theme.text_faint};")
        if vm.is_stale and vm.stale_minutes:
            self._foot_left.setText(f"{vm.stale_minutes} 分钟前更新 · 每 {POLL_INTERVAL_SEC} 秒刷新")
            self._foot_left.setStyleSheet(f"color: {theme.accent_warn};")
        elif vm.updated_time_text:
            self._foot_left.setText(f"{vm.updated_time_text} 更新 · 每 {POLL_INTERVAL_SEC} 秒刷新")
            self._foot_left.setStyleSheet(f"color: {theme.text_faint};")
        else:
            self._foot_left.setText("正在获取额度…")
            self._foot_left.setStyleSheet(f"color: {theme.text_faint};")

        if raw_trend is not None:
            self.trend_card.update_trend(vm, raw_trend)

        self._header.update()
        self.update()
        self._refit_height()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._owner._sync_live_backdrop(refresh=True)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._owner._sync_live_backdrop(refresh=False)

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        if getattr(self._owner, "_use_live_backdrop", False) and SHARED_LIVE_BACKDROP.is_dragging:
            return
        self._owner._sync_live_backdrop(refresh=True)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._owner._sync_live_backdrop(refresh=True)

    def shell_rect(self) -> QRectF:
        pad = float(self._owner.theme.shadow_pad)
        return QRectF(pad, pad, max(1.0, self.width() - 2.0 * pad), max(1.0, self.height() - 2.0 * pad))

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        th = self._owner.theme
        th.paint_shell(p, self, self.shell_rect(), th.panel_radius)

    def enterEvent(self, event) -> None:
        self._owner._collapse_timer.stop()
        self._owner._expand()

    def leaveEvent(self, event) -> None:
        self._owner._collapse_timer.start()

    def contextMenuEvent(self, event) -> None:
        self._owner.show_context_menu(event.globalPos())


class PillContent(QWidget):
    """小窗胶囊里的图形与文字区域（不含右侧悬停图钉）。"""

    def __init__(self, owner: "QuotaWidget") -> None:
        super().__init__()
        self._owner = owner
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def ideal_width(self) -> int:
        vm = self._owner.view_model
        th = self._owner.theme
        parts = self._parts(vm, th)
        if th.is_instrument:
            w = 58 + 21
            if parts["icon"]:
                w += 18
            w += _text_w(th, parts["main"], 12, bold=True)
            if parts["sub"]:
                w += 6 + _text_w(th, parts["sub"], 12, bold=False)
            return max(136, w + 4)

        w = 22 + 8
        if parts["icon"]:
            w += 19
        w += _text_w(th, parts["main"], 13, bold=True)
        if parts["sub"]:
            w += 7 + _text_w(th, parts["sub"], 12, bold=False)
        return max(118, w + 6)

    @staticmethod
    def _parts(vm: WidgetViewModel, th: Theme) -> dict:
        if vm.is_stale:
            mins = vm.stale_minutes or 0
            return {
                "icon": "warn",
                "main": f"已过期 {mins}M" if th.is_instrument else f"数据 {mins} 分钟未更新",
                "main_color": th.accent_warn,
                "sub": "",
            }
        f = vm.focus
        if f is None:
            has_err = any(p.error and p.error != "加载中…" for p in vm.pools)
            return {
                "icon": "warn" if has_err else None,
                "main": "暂不可用" if has_err else "加载中…",
                "main_color": th.accent_warn if has_err else th.text_sub,
                "sub": "",
            }
        if th.is_instrument:
            if f.status == "burst":
                return {
                    "icon": f.pool_id,
                    "main": f"5H {round(f.five_hour_remain_pct or 0):02d}",
                    "main_color": th.accent_red,
                    "sub": f.reset_5h_text.replace(" 分钟", "M").replace(" 小时", "H").replace(" ", ""),
                }
            if f.status == "fast":
                return {
                    "icon": f.pool_id,
                    "main": f"{round(f.weekly_remain_pct or 0):02d}%",
                    "main_color": th.accent_red,
                    "sub": f"撑{_fmt_days(f.runway_days)}D",
                }
            if f.status == "tight":
                return {
                    "icon": f.pool_id,
                    "main": f"{round(f.weekly_remain_pct or 0):02d}%",
                    "main_color": th.accent_warn,
                    "sub": f"撑{_fmt_days(f.runway_days)}D",
                }
            return {
                "icon": f.pool_id,
                "main": f"{round(f.weekly_remain_pct or 0):02d}%",
                "main_color": th.text_main,
                "sub": f"{_fmt_days(f.reset_weekly_days)}D",
            }
        if f.status == "burst":
            return {
                "icon": f.pool_id,
                "main": f"5h {round(f.five_hour_remain_pct or 0)}%",
                "main_color": th.accent_red,
                "sub": f"{f.reset_5h_text}后恢复" if f.reset_5h_text else "稍后恢复",
            }
        if f.status == "fast":
            return {
                "icon": f.pool_id,
                "main": f"{round(f.weekly_remain_pct or 0)}%",
                "main_color": th.accent_red,
                "sub": "撑不到重置",
            }
        if f.status == "tight":
            return {
                "icon": f.pool_id,
                "main": f"{round(f.weekly_remain_pct or 0)}%",
                "main_color": th.accent_warn,
                "sub": "节奏偏紧",
            }
        return {
            "icon": f.pool_id,
            "main": f"{round(f.weekly_remain_pct or 0)}%",
            "main_color": th.text_main,
            "sub": f"{_fmt_days(f.reset_weekly_days)} 天后重置",
        }

    def paintEvent(self, event) -> None:
        vm = self._owner.view_model
        th = self._owner.theme
        parts = self._parts(vm, th)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        h = float(self.height())
        cy = h / 2.0
        x = 0.0

        if th.is_instrument:
            draw_dot_matrix(p, QRectF(x, 0.0, 58.0, h), vm.pools, dim_all=vm.is_stale)
            x += 58.0 + 10.0
            p.setPen(QPen(parse_color(th.divider_color), 1.0))
            p.drawLine(QPointF(x, cy - 8.0), QPointF(x, cy + 8.0))
            x += 11.0
            if parts["icon"] == "warn":
                draw_warning_icon(p, QRectF(x, cy - 6.5, 13.0, 13.0), parse_color(th.accent_warn))
                x += 18.0
            elif parts["icon"]:
                alert = (not vm.is_stale) and vm.focus is not None and vm.focus.status in ("burst", "fast")
                warn = (not vm.is_stale) and vm.focus is not None and vm.focus.status == "tight"
                draw_model_icon(p, QRectF(x, cy - 6.5, 13.0, 13.0), parts["icon"],
                                mono_color=th.icon_mono_color(alert, warn=warn))
                x += 18.0
            p.setFont(_make_font(th, 12, bold=True))
            p.setPen(parse_color(parts["main_color"]))
            mw = _text_w(th, parts["main"], 12, bold=True)
            p.drawText(QRectF(x, 0.0, mw + 6.0, h), Qt.AlignVCenter | Qt.AlignLeft, parts["main"])
            x += mw + 6.0
            if parts["sub"]:
                p.setFont(_make_font(th, 12))
                p.setPen(parse_color(th.text_sub))
                p.drawText(QRectF(x, 0.0, max(10.0, self.width() - x), h),
                           Qt.AlignVCenter | Qt.AlignLeft, parts["sub"])
            return

        draw_activity_rings(p, QRectF(x, cy - 11.0, 22.0, 22.0), vm.pools,
                            stroke_width=2.4, gap=1.0, dim_all=vm.is_stale)
        x += 22.0 + 8.0
        if parts["icon"] == "warn":
            draw_warning_icon(p, QRectF(x, cy - 7.0, 14.0, 14.0), parse_color(th.accent_warn))
            x += 19.0
        elif parts["icon"]:
            draw_model_icon(p, QRectF(x, cy - 7.0, 14.0, 14.0), parts["icon"])
            x += 19.0
        p.setFont(_make_font(th, 13, bold=True))
        p.setPen(parse_color(parts["main_color"]))
        mw = _text_w(th, parts["main"], 13, bold=True)
        p.drawText(QRectF(x, 0.0, mw + 6.0, h), Qt.AlignVCenter | Qt.AlignLeft, parts["main"])
        x += mw + 7.0
        if parts["sub"]:
            p.setFont(_make_font(th, 12))
            p.setPen(parse_color(th.text_sub))
            p.drawText(QRectF(x, 0.0, max(10.0, self.width() - x), h),
                       Qt.AlignVCenter | Qt.AlignLeft, parts["sub"])


class QuotaWidget(QWidget):
    codex_updated = Signal(object)
    agy_updated = Signal(object)
    agy_failed = Signal(str, float)
    telemetry_updated = Signal(str, object)

    def __init__(self, enable_tray: bool = True, enable_live_backdrop: Optional[bool] = None) -> None:
        super().__init__()
        settings = load_settings()
        self._pinned = bool(settings.get("pinned", True))
        self.theme: Theme = get_theme(settings.get("theme", DEFAULT_THEME))
        self._use_live_backdrop = enable_tray if enable_live_backdrop is None else bool(enable_live_backdrop)
        self.store = QuotaStore()
        self.view_model: WidgetViewModel = self.store.build_view_model()
        self._raw_trend: Dict[str, List[Tuple[float, float]]] = {}
        self.open_pool_id: Optional[str] = None
        self._expanded = False
        self._menu_open = False
        self._press_pos = None
        self._drag_phys_origin: Optional[Tuple[int, int, int, int, int, int]] = None
        self._last_drag_phys: Optional[Tuple[int, int]] = None
        self._atomic_drag_active = False
        self._dragging = False
        self.refresh_callback = None

        flags = Qt.FramelessWindowHint | Qt.Tool
        if self._pinned:
            flags |= Qt.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WA_TranslucentBackground)

        self._collapse_timer = QTimer(self)
        self._collapse_timer.setSingleShot(True)
        self._collapse_timer.setInterval(260)
        self._collapse_timer.timeout.connect(self._try_collapse)

        self._recovering_dpi = False
        self._watched_screens: set[int] = set()
        self._dpi_sync_timer = QTimer(self)
        self._dpi_sync_timer.setSingleShot(True)
        self._dpi_sync_timer.setInterval(700)
        self._dpi_sync_timer.timeout.connect(self._on_display_resync)
        app = QApplication.instance()
        if app is not None:
            app.screenAdded.connect(self._schedule_display_resync)
            app.screenRemoved.connect(self._schedule_display_resync)
            app.primaryScreenChanged.connect(self._schedule_display_resync)
            for scr in app.screens():
                self._watch_screen(scr)

        self._build_ui()
        if self._use_live_backdrop:
            SHARED_LIVE_BACKDROP.register(self)
            SHARED_LIVE_BACKDROP.register(self.popup)
        if enable_tray:
            self._build_tray()
        else:
            self.tray = None

        self._popup_anim = QPropertyAnimation(self.popup, b"windowOpacity", self)
        self._popup_anim.setDuration(EXPAND_MS)
        self._popup_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._popup_anim.finished.connect(self._on_popup_faded)

        self.codex_updated.connect(self._on_codex)
        self.agy_updated.connect(self._on_agy)
        self.agy_failed.connect(self._on_agy_failed)
        self.telemetry_updated.connect(self._on_telemetry)

        self._restore_pos()
        self._reload_raw_trend()
        self._apply_state()

    def _watch_screen(self, screen) -> None:
        if screen is None or id(screen) in self._watched_screens:
            return
        self._watched_screens.add(id(screen))
        screen.logicalDotsPerInchChanged.connect(self._schedule_display_resync)
        screen.geometryChanged.connect(self._schedule_display_resync)

    def _schedule_display_resync(self, arg=None) -> None:
        if arg is not None and hasattr(arg, "logicalDotsPerInchChanged"):
            self._watch_screen(arg)
        timer = getattr(self, "_dpi_sync_timer", None)
        if timer is not None:
            timer.start()

    def nativeEvent(self, eventType, message):
        try:
            if eventType == b"windows_generic_MSG" and message:
                msg = ctypes.cast(int(message), ctypes.POINTER(_WinMSG)).contents
                if msg.message in (_WM_DPICHANGED, _WM_DISPLAYCHANGE) or (
                    msg.message == _WM_POWERBROADCAST and msg.wParam in _PBT_RESUME_EVENTS
                ):
                    self._schedule_display_resync()
        except Exception:
            pass
        return super().nativeEvent(eventType, message)

    def _recover_dpi_scale(self, force: bool = False) -> bool:
        if getattr(self, "_recovering_dpi", False):
            return False
        if not force:
            mismatched = (self.isVisible() and _win_dpi_mismatch(self)) or (
                self.popup.isVisible() and _win_dpi_mismatch(self.popup)
            )
            if not mismatched:
                self.move(self._clamp_pos(self.pos()))
                return False
        self._recovering_dpi = True
        try:
            saved_pos = self.pos()
            was_visible = self.isVisible()
            was_expanded = self._expanded
            self.popup.hide()
            self.hide()
            for win in (self.popup, self):
                wh = win.windowHandle()
                if wh is not None:
                    wh.destroy()
            if self._use_live_backdrop:
                SHARED_LIVE_BACKDROP.invalidate_cache()
            if was_visible:
                self.show()
                self._apply_pin()
            self._resize_pill(anchor_right=False, force=True)
            self.move(self._clamp_pos(saved_pos))
            self.popup.sync_view_model(self.view_model, self.theme, self.open_pool_id, raw_trend=self._raw_trend)
            self._sync_live_backdrop(refresh=True)
            if was_expanded and was_visible:
                self._expand()
            return True
        finally:
            self._recovering_dpi = False

    def _on_display_resync(self) -> None:
        self._recover_dpi_scale(force=False)

    def _sync_live_backdrop(self, refresh: bool = False) -> None:
        if not getattr(self, "_use_live_backdrop", False):
            return
        want = self.theme.is_clear_glass and self.isVisible()
        SHARED_LIVE_BACKDROP.set_enabled(want)
        SHARED_LIVE_BACKDROP.sync_widget_state(self)
        if hasattr(self, "popup"):
            SHARED_LIVE_BACKDROP.sync_widget_state(self.popup)
        if want and refresh and not SHARED_LIVE_BACKDROP.is_dragging:
            SHARED_LIVE_BACKDROP.request_refresh()

    def _reload_raw_trend(self) -> None:
        days = self.popup.trend_card.history_days() if hasattr(self, "popup") else 1.08
        self._raw_trend = load_multi_pool_trend(days=days)

    def refresh_trend_only(self) -> None:
        self._reload_raw_trend()
        self.popup.trend_card.update_trend(self.view_model, self._raw_trend)

    @property
    def theme_id(self) -> str:
        return self.theme.id

    @property
    def _row_widgets(self) -> Dict[str, PoolRowWidget]:
        return self.popup._row_widgets

    # ---- UI 构建 ----
    def _build_ui(self) -> None:
        self._lay = QHBoxLayout(self)
        self._lay.setSpacing(6)
        self.content = PillContent(self)
        self.pin = PinButton(self._pinned, self.theme)
        self.pin.toggled.connect(self._set_pinned)
        self.pin.hide()  # 默认隐藏，鼠标移到小窗上才出现
        self._lay.addWidget(self.content, 1)
        self._lay.addWidget(self.pin, 0, Qt.AlignVCenter)

        pflags = Qt.Tool | Qt.FramelessWindowHint
        if self._pinned:
            pflags |= Qt.WindowStaysOnTopHint
        self.popup = PanelPopup(self, pflags)
        self.popup.hide()
        self._sync_pill_margins()
        self._resize_pill(anchor_right=False)

    def _sync_pill_margins(self) -> None:
        pad = self.theme.shadow_pad
        left = pad + (10 if self.theme.is_instrument else 7)
        right = pad + (8 if self.pin.isVisible() else (12 if self.theme.is_instrument else 14))
        self._lay.setContentsMargins(left, pad, right, pad)

    def _pill_shell_rect(self) -> QRectF:
        pad = float(self.theme.shadow_pad)
        return QRectF(pad, pad, max(1.0, self.width() - 2.0 * pad), float(self.theme.pill_height))

    def _resize_pill(self, anchor_right: bool = True, force: bool = False) -> None:
        self._sync_pill_margins()
        m = self._lay.contentsMargins()
        cw = self.content.ideal_width()
        self.content.setFixedSize(cw, self.theme.pill_height)
        pin_w = (self.pin.width() + self._lay.spacing()) if self.pin.isVisible() else 0
        new_w = m.left() + cw + pin_w + m.right()
        new_h = self.theme.pill_height + 2 * self.theme.shadow_pad
        if not force and self.width() == new_w and self.height() == new_h:
            return
        old_right = self.x() + self.width()
        screen = QApplication.screenAt(self.geometry().center()) or QApplication.primaryScreen()
        keep_right = False
        if anchor_right and screen is not None:
            keep_right = self.geometry().center().x() >= screen.availableGeometry().center().x()
        self.resize(new_w, new_h)
        if keep_right:
            self.move(self._clamp_pos(QPoint(old_right - new_w, self.y())))
        elif screen is not None:
            self.move(self._clamp_pos(self.pos()))
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        self.theme.paint_shell(p, self, self._pill_shell_rect(), self.theme.pill_radius)

    # ---- 托盘 ----
    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(QIcon(str(APP_ICON)), self)
        self.tray.setToolTip("Codex + Antigravity Quota Widget")
        self.tray.activated.connect(self._on_tray_activated)
        m = QMenu()
        self.tray_show = m.addAction("显示悬浮条")
        self.tray_show.setCheckable(True)
        self.tray_show.setChecked(True)
        self.tray_show.toggled.connect(self._set_visible)
        self.tray_pin = m.addAction("窗口置顶")
        self.tray_pin.setCheckable(True)
        self.tray_pin.setChecked(self._pinned)
        self.tray_pin.toggled.connect(self._set_pinned)
        m.addSeparator()
        self.tray_theme_menu = self._populate_theme_menu(m.addMenu("外观"))
        m.addSeparator()
        m.addAction("立即刷新", self._refresh)
        m.addAction("打开用量页", lambda: QDesktopServices.openUrl(QUrl(USAGE_PAGE)))
        m.addSeparator()
        m.addAction("退出", QApplication.quit)
        m.aboutToShow.connect(self._sync_tray_menu)
        self.tray_menu = m
        self._apply_menu_style(m)
        self.tray.setContextMenu(m)
        self.tray.show()

    def _populate_theme_menu(self, menu: QMenu) -> QMenu:
        group = QActionGroup(menu)
        group.setExclusive(True)
        menu._theme_actions = {}  # type: ignore[attr-defined]
        for tid in THEME_ORDER:
            act = menu.addAction(THEME_LABELS[tid])
            act.setCheckable(True)
            act.setChecked(tid == self.theme_id)
            act.triggered.connect(lambda _checked, t=tid: self.set_theme(t))
            group.addAction(act)
            menu._theme_actions[tid] = act  # type: ignore[attr-defined]
        return menu

    def _apply_menu_style(self, menu: QMenu) -> None:
        qss = self.theme.menu_qss()
        menu.setStyleSheet(qss)
        for sub in menu.findChildren(QMenu):
            sub.setStyleSheet(qss)

    def _sync_tray_menu(self) -> None:
        if self.tray is None:
            return
        for act, value in ((self.tray_show, self.isVisible()), (self.tray_pin, self._pinned)):
            act.blockSignals(True)
            act.setChecked(value)
            act.blockSignals(False)
        for tid, act in self.tray_theme_menu._theme_actions.items():  # type: ignore[attr-defined]
            act.blockSignals(True)
            act.setChecked(tid == self.theme_id)
            act.blockSignals(False)

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._set_visible(True)

    def _set_visible(self, visible: bool) -> None:
        if visible:
            self.show()
            self.raise_()
            self._apply_pin()
        else:
            self._expanded = False
            self.popup.hide()
            self.hide()
        self._sync_live_backdrop(refresh=visible)

    def _refresh(self) -> None:
        if self.refresh_callback:
            self.refresh_callback()

    # ---- 主题切换 ----
    def set_theme(self, theme_id: str) -> None:
        new_theme = get_theme(theme_id)
        self.theme = new_theme
        self.pin.set_theme(new_theme)
        if self.tray is not None:
            self._apply_menu_style(self.tray_menu)
        settings = load_settings()
        settings["theme"] = new_theme.id
        save_settings(settings)
        self._apply_state()

    def toggle_row(self, pool_id: str) -> None:
        self.open_pool_id = None if self.open_pool_id == pool_id else pool_id
        self.popup.sync_view_model(self.view_model, self.theme, self.open_pool_id, raw_trend=self._raw_trend)
        if self._use_live_backdrop and SHARED_LIVE_BACKDROP.is_dragging:
            SHARED_LIVE_BACKDROP.invalidate_drag_overlays()
        if self._expanded:
            self._place_popup()

    # ---- 位置与生命周期 ----
    def _clamp_pos(self, pos: QPoint) -> QPoint:
        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        if screen is None:
            return pos
        g = screen.availableGeometry()
        pad = self.theme.shadow_pad
        x = min(max(pos.x(), g.left() - pad), max(g.left() - pad, g.right() - self.width() + pad + 1))
        y = min(max(pos.y(), g.top() - pad), max(g.top() - pad, g.bottom() - self.height() + pad + 1))
        return QPoint(x, y)

    def _restore_pos(self) -> None:
        pos = load_settings().get("pos")
        if isinstance(pos, list) and len(pos) == 2:
            self.move(self._clamp_pos(QPoint(int(pos[0]), int(pos[1]))))
        else:
            screen = QApplication.primaryScreen()
            if screen is not None:
                g = screen.availableGeometry()
                self.move(self._clamp_pos(QPoint(g.right() - self.width() - 4, g.bottom() - 84)))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_live_backdrop(refresh=True)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._sync_live_backdrop(refresh=False)
        if self.isVisible() and _win_dpi_mismatch(self):
            self._recover_dpi_scale(force=True)

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        if getattr(self, "_use_live_backdrop", False) and SHARED_LIVE_BACKDROP.is_dragging:
            return
        self._sync_live_backdrop(refresh=True)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_live_backdrop(refresh=True)

    def closeEvent(self, event) -> None:
        settings = load_settings()
        settings["pos"] = [self.x(), self.y()]
        save_settings(settings)
        if self._use_live_backdrop:
            SHARED_LIVE_BACKDROP.unregister(self.popup)
            SHARED_LIVE_BACKDROP.unregister(self)
            SHARED_LIVE_BACKDROP.shutdown()
        self.popup.close()
        super().closeEvent(event)

    # ---- 置顶开关 ----
    def _set_pinned(self, pinned: bool) -> None:
        if pinned == self._pinned:
            return
        self._pinned = pinned
        self.pin.set_pinned(pinned)
        self._apply_pin()
        settings = load_settings()
        settings["pinned"] = pinned
        save_settings(settings)

    def _apply_pin(self) -> None:
        for win in (self, getattr(self, "popup", None)):
            if win is None:
                continue
            ctypes.windll.user32.SetWindowPos(
                ctypes.c_void_p(int(win.winId())),
                ctypes.c_void_p(-1 if self._pinned else -2),
                0, 0, 0, 0,
                0x0001 | 0x0002 | 0x0010,
            )

    # ---- 展开 / 收起 ----
    def enterEvent(self, event) -> None:
        if self.isVisible() and _win_dpi_mismatch(self):
            self._recover_dpi_scale(force=True)
        if self.pin.isHidden():
            self.pin.show()
            self._resize_pill(anchor_right=True)
        self._expand()

    def leaveEvent(self, event) -> None:
        if not self._menu_open and not self.pin.isHidden():
            self.pin.hide()
            self._resize_pill(anchor_right=True)
        self._collapse_timer.start()

    def _expand(self) -> None:
        self._collapse_timer.stop()
        self._expanded = True
        self.popup.sync_view_model(self.view_model, self.theme, self.open_pool_id, raw_trend=self._raw_trend)
        self._place_popup()
        if self.popup.isHidden():
            self.popup.setWindowOpacity(0.0)
            self.popup.show()
            self.popup._refit_height()
            self._place_popup()
        self._sync_live_backdrop(refresh=True)
        self._fade_popup(1.0)
        self.raise_()
        self.popup.raise_()

    def _try_collapse(self) -> None:
        if not self._expanded or self._menu_open:
            return
        if self.underMouse() or self.popup.underMouse():
            return
        self._expanded = False
        self._fade_popup(0.0)

    def _fade_popup(self, target: float) -> None:
        self._popup_anim.stop()
        self._popup_anim.setStartValue(self.popup.windowOpacity())
        self._popup_anim.setEndValue(target)
        self._popup_anim.start()

    def _on_popup_faded(self) -> None:
        if not self._expanded:
            self.popup.hide()
            self._sync_live_backdrop(refresh=False)
        if self.isVisible() and _win_dpi_mismatch(self):
            self._recover_dpi_scale(force=True)

    def _place_popup(self) -> None:
        self.popup._refit_height()
        pad = self.theme.shadow_pad
        pw_vis = self.popup.width() - 2 * pad
        ph_vis = self.popup.height() - 2 * pad
        bar_l = self.x() + pad
        bar_r = self.x() + self.width() - pad
        bar_t = self.y() + pad
        bar_b = self.y() + self.height() - pad

        screen = QApplication.screenAt(self.geometry().center()) or QApplication.primaryScreen()
        if screen is None:
            self.popup.move(bar_l - pad, bar_b + 6 - pad)
            return
        g = screen.availableGeometry()
        vx = bar_l
        if vx + pw_vis > g.right() + 1:
            vx = bar_r - pw_vis
        vx = max(g.left(), min(vx, g.right() - pw_vis + 1))

        vy = bar_b + 6
        if vy + ph_vis > g.bottom() + 1:
            vy = bar_t - ph_vis - 6
        vy = max(g.top(), min(vy, g.bottom() - ph_vis + 1))
        self.popup.move(vx - pad, vy - pad)

    # ---- 拖动 / 点击 / 右键菜单 ----
    def _clamp_phys_pos(self, px: int, py: int, pw: int, ph: int) -> Tuple[int, int]:
        ml, mt, mr, mb = get_monitor_work_phys_rect(px + pw // 2, py + ph // 2)
        pad_phys = int(round(self.theme.shadow_pad * self.devicePixelRatioF()))
        x = min(max(px, ml - pad_phys), max(ml - pad_phys, mr - pw + pad_phys))
        y = min(max(py, mt - pad_phys), max(mt - pad_phys, mb - ph + pad_phys))
        return int(x), int(y)

    def _place_popup_phys(self, bar_x: int, bar_y: int, bar_w: int, bar_h: int) -> Optional[Tuple[int, int]]:
        pop_rect = get_window_phys_rect(int(self.popup.winId()))
        if pop_rect is None:
            return None
        pop_w, pop_h = pop_rect[2], pop_rect[3]
        dpr = float(self.devicePixelRatioF())
        pad_phys = int(round(self.theme.shadow_pad * dpr))
        gap_phys = int(round(6 * dpr))
        pw_vis = pop_w - 2 * pad_phys
        ph_vis = pop_h - 2 * pad_phys
        bar_l = bar_x + pad_phys
        bar_r = bar_x + bar_w - pad_phys
        bar_t = bar_y + pad_phys
        bar_b = bar_y + bar_h - pad_phys
        ml, mt, mr, mb = get_monitor_work_phys_rect(bar_x + bar_w // 2, bar_y + bar_h // 2)
        vx = bar_l
        if vx + pw_vis > mr:
            vx = bar_r - pw_vis
        vx = max(ml, min(vx, mr - pw_vis))
        vy = bar_b + gap_phys
        if vy + ph_vis > mb:
            vy = bar_t - ph_vis - gap_phys
        vy = max(mt, min(vy, mb - ph_vis))
        return int(vx - pad_phys), int(vy - pad_phys)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            self._press_pos = (e.globalPosition().toPoint(), self.pos())
            self._dragging = False
            self._atomic_drag_active = False
            self._last_drag_phys = None
            cpos = get_cursor_phys_pos()
            wrect = get_window_phys_rect(int(self.winId()))
            if cpos is not None and wrect is not None:
                self._drag_phys_origin = (cpos[0], cpos[1], wrect[0], wrect[1], wrect[2], wrect[3])
            else:
                self._drag_phys_origin = None

    def mouseMoveEvent(self, e) -> None:
        if self._press_pos is None:
            return
        gpos, origin = self._press_pos
        delta = e.globalPosition().toPoint() - gpos
        if self._dragging or delta.manhattanLength() > 4:
            clear_live = self._use_live_backdrop and self.theme.is_clear_glass
            if not self._dragging and clear_live:
                SHARED_LIVE_BACKDROP.begin_drag()
            self._dragging = True
            if clear_live and self._drag_phys_origin is not None:
                cpos = get_cursor_phys_pos()
                if cpos is not None:
                    pcx, pcy, ox, oy, ow, oh = self._drag_phys_origin
                    nx, ny = self._clamp_phys_pos(ox + (cpos[0] - pcx), oy + (cpos[1] - pcy), ow, oh)
                    if (nx, ny) == self._last_drag_phys:
                        return
                    if SHARED_LIVE_BACKDROP.atomic_render_and_move(
                        self, nx, ny, shell_rect=self._pill_shell_rect(), radius=self.theme.pill_radius
                    ):
                        self._last_drag_phys = (nx, ny)
                        self._atomic_drag_active = True
                        if self._expanded and self.popup.isVisible():
                            ppos = self._place_popup_phys(nx, ny, ow, oh)
                            if ppos is not None:
                                SHARED_LIVE_BACKDROP.atomic_render_and_move(
                                    self.popup,
                                    ppos[0],
                                    ppos[1],
                                    shell_rect=self.popup.shell_rect(),
                                    radius=self.theme.panel_radius,
                                )
                        return
            self.move(self._clamp_pos(origin + delta))
            self.update()
            if self._expanded:
                self._place_popup()

    def mouseReleaseEvent(self, e) -> None:
        was_dragging = self._dragging
        was_atomic = self._atomic_drag_active
        press_pos = self._press_pos
        if e.button() == Qt.LeftButton and not was_dragging:
            QDesktopServices.openUrl(QUrl(USAGE_PAGE))
        self._press_pos = None
        self._drag_phys_origin = None
        self._last_drag_phys = None
        self._dragging = False
        self._atomic_drag_active = False
        if was_atomic and press_pos is not None:
            final_pos = self._clamp_pos(press_pos[1] + (e.globalPosition().toPoint() - press_pos[0]))
            self.move(final_pos)
            if self._expanded:
                self._place_popup()
        if was_dragging and self._use_live_backdrop and self.theme.is_clear_glass:
            SHARED_LIVE_BACKDROP.end_drag()

    def contextMenuEvent(self, e) -> None:
        self.show_context_menu(e.globalPos())

    def show_context_menu(self, global_pos: QPoint) -> None:
        self._menu_open = True
        self._collapse_timer.stop()
        m = QMenu(self)
        if self.refresh_callback:
            m.addAction("立即刷新", self._refresh)
        m.addAction("打开用量页", lambda: QDesktopServices.openUrl(QUrl(USAGE_PAGE)))
        m.addSeparator()
        self._populate_theme_menu(m.addMenu("外观"))
        m.addSeparator()
        pin_action = m.addAction("窗口置顶")
        pin_action.setCheckable(True)
        pin_action.setChecked(self._pinned)
        pin_action.toggled.connect(self._set_pinned)
        m.addAction("收起到托盘", lambda: self._set_visible(False))
        m.addSeparator()
        m.addAction("退出", QApplication.quit)
        self._apply_menu_style(m)
        try:
            m.exec(global_pos)
        finally:
            self._menu_open = False
            if not self.underMouse() and not self.pin.isHidden():
                self.pin.hide()
                self._resize_pill(anchor_right=True)
            if not self.underMouse() and not self.popup.underMouse():
                self._collapse_timer.start()

    # ---- 线程安全数据入口 ----
    def submit_codex(self, snapshot: UsageSnapshot) -> None:
        self.codex_updated.emit(snapshot)

    def submit_agy(self, pools: Dict[str, PoolSnapshot]) -> None:
        self.agy_updated.emit(pools)

    def submit_agy_error(self, err: str, ts: float) -> None:
        self.agy_failed.emit(err, ts)

    def submit_telemetry(self, pool_id: str, telemetry: PoolTelemetry) -> None:
        self.telemetry_updated.emit(pool_id, telemetry)

    def _on_codex(self, snap: UsageSnapshot) -> None:
        if snap.weekly is not None:
            append_sample(snap, pool="codex")
            self._reload_raw_trend()
            self.store.record_codex_success(snap)
        else:
            self.store.record_codex_error(snap.error or "Codex 拉取失败", snap.fetched_at)
        self._apply_state()

    def _on_agy(self, pools: Dict[str, PoolSnapshot]) -> None:
        for psnap in pools.values():
            append_sample(psnap)
        self._reload_raw_trend()
        self.store.record_agy_success(pools)
        self._apply_state()

    def _on_agy_failed(self, err: str, ts: float) -> None:
        self.store.record_agy_error(err, now=ts)
        self._apply_state()

    def _on_telemetry(self, pool_id: str, telemetry: PoolTelemetry) -> None:
        self.store.set_telemetry(pool_id, telemetry)
        self._apply_state()

    def _apply_state(self) -> None:
        self.view_model = self.store.build_view_model(
            history_loader=lambda pid: load_samples(days=14.0, pool=pid),
        )
        self._resize_pill(anchor_right=True)
        self.content.update()
        self.update()
        self.popup.sync_view_model(self.view_model, self.theme, self.open_pool_id, raw_trend=self._raw_trend)
        if self._use_live_backdrop and SHARED_LIVE_BACKDROP.is_dragging:
            SHARED_LIVE_BACKDROP.invalidate_drag_overlays()
        if self._expanded:
            self._place_popup()
        self._sync_live_backdrop(refresh=False)
        if self.isVisible() and _win_dpi_mismatch(self):
            self._recover_dpi_scale(force=True)
