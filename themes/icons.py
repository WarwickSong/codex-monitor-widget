"""纯 QPainter 矢量图标、同心圆环、点阵与刻度尺绘制器。"""
from __future__ import annotations

import math
from typing import Optional, Sequence

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF

from themes.base import CLAUDE_ICON_COLOR, FALLBACK_POOL_COLOR, POOL_COLORS, pool_color
from viewmodel import PoolView


def draw_model_icon(
    p: QPainter,
    rect: QRectF,
    pool_id: str,
    mono_color: Optional[QColor] = None,
) -> None:
    """绘制模型风格图标（对齐 prototypes/quota_widget_three_themes.html）。"""
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    p.translate(rect.left(), rect.top())
    scale = min(rect.width(), rect.height()) / 16.0
    p.scale(scale, scale)

    if pool_id == "codex":
        c = mono_color if mono_color is not None else QColor(POOL_COLORS["codex"])
        pen = QPen(c, 1.4)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(1.2, 2.2, 13.6, 11.6), 3.2, 3.2)
        p.drawPolyline(QPolygonF([QPointF(4.6, 6.2), QPointF(6.9, 8.1), QPointF(4.6, 10.0)]))
        p.drawLine(QPointF(8.5, 10.0), QPointF(11.4, 10.0))
    elif pool_id == "gemini":
        path = QPainterPath()
        path.moveTo(8.0, 0.8)
        path.quadTo(8.9, 7.1, 15.2, 8.0)
        path.quadTo(8.9, 8.9, 8.0, 15.2)
        path.quadTo(7.1, 8.9, 0.8, 8.0)
        path.quadTo(7.1, 7.1, 8.0, 0.8)
        path.closeSubpath()
        p.setPen(Qt.NoPen)
        if mono_color is not None:
            p.setBrush(mono_color)
        else:
            grad = QLinearGradient(2.0, 14.0, 14.0, 2.0)
            grad.setColorAt(0.0, QColor("#4E8DF5"))
            grad.setColorAt(0.55, QColor("#9B72F2"))
            grad.setColorAt(1.0, QColor("#E07FA0"))
            p.setBrush(QBrush(grad))
        p.drawPath(path)
    elif pool_id == "claude":
        c = mono_color if mono_color is not None else QColor(CLAUDE_ICON_COLOR)
        lengths = (7.1, 6.0, 6.8, 5.6, 7.2, 6.2, 6.6, 5.8, 7.0, 6.1, 6.9, 5.7)
        path = QPainterPath()
        for i, length in enumerate(lengths):
            th = math.radians(i * 30.0 + 8.0)
            w = 0.95
            tx = 8.0 + length * math.cos(th)
            ty = 8.0 + length * math.sin(th)
            bx = -math.sin(th) * w
            by = math.cos(th) * w
            path.moveTo(8.0 + bx, 8.0 + by)
            path.lineTo(tx, ty)
            path.lineTo(8.0 - bx, 8.0 - by)
            path.closeSubpath()
        p.setBrush(c)
        pen = QPen(c, 0.5)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.drawPath(path)
    else:
        c = mono_color if mono_color is not None else QColor(FALLBACK_POOL_COLOR)
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        poly = QPolygonF([QPointF(8.0, 2.0), QPointF(14.0, 8.0), QPointF(8.0, 14.0), QPointF(2.0, 8.0)])
        p.drawPolygon(poly)

    p.restore()


def draw_warning_icon(p: QPainter, rect: QRectF, color: QColor) -> None:
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    p.translate(rect.left(), rect.top())
    scale = min(rect.width(), rect.height()) / 16.0
    p.scale(scale, scale)
    pen = QPen(color, 1.5)
    pen.setJoinStyle(Qt.RoundJoin)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(QPolygonF([QPointF(8.0, 2.0), QPointF(14.5, 13.5), QPointF(1.5, 13.5)]))
    p.drawLine(QPointF(8.0, 6.4), QPointF(8.0, 9.4))
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    p.drawEllipse(QPointF(8.0, 11.5), 0.95, 0.95)
    p.restore()


def draw_chevron(p: QPainter, rect: QRectF, expanded: bool, color: QColor) -> None:
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    cx, cy = rect.center().x(), rect.center().y()
    p.translate(cx, cy)
    if expanded:
        p.rotate(180.0)
    scale = min(rect.width(), rect.height()) / 12.0
    p.scale(scale, scale)
    pen = QPen(color, 1.4)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawPolyline(QPolygonF([QPointF(-3.0, -1.5), QPointF(0.0, 1.5), QPointF(3.0, -1.5)]))
    p.restore()


def draw_activity_rings(
    p: QPainter,
    rect: QRectF,
    pools: Sequence[PoolView],
    stroke_width: float,
    gap: float,
    dim_all: bool = False,
) -> None:
    """绘制最多三个同心活动圆环（外→内：Codex / Gemini / Claude Opus）。"""
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    size = min(rect.width(), rect.height())
    cx, cy = rect.center().x(), rect.center().y()
    r = (size - stroke_width) / 2.0

    ring_pools = [pv for pv in pools if pv.pool_id in ("codex", "gemini", "claude")][:3]
    if not ring_pools:
        ring_pools = list(pools)[:3]

    for pv in ring_pools:
        if r <= 1.0:
            break
        box = QRectF(cx - r, cy - r, 2.0 * r, 2.0 * r)
        track = QPen(QColor(255, 255, 255, 38), stroke_width)
        track.setCapStyle(Qt.RoundCap)
        p.setPen(track)
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(box)

        if pv.weekly_remain_pct is not None and pv.weekly_remain_pct > 0:
            c = QColor(pool_color(pv.pool_id))
            if dim_all or pv.status in ("burst", "unavail"):
                c.setAlpha(92)
            pen = QPen(c, stroke_width)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            span = -int(round(max(0.0, min(100.0, pv.weekly_remain_pct)) / 100.0 * 360.0 * 16.0))
            p.drawArc(box, 90 * 16, span)

        r -= stroke_width + gap

    p.restore()


def draw_dot_matrix(
    p: QPainter,
    rect: QRectF,
    pools: Sequence[PoolView],
    dim_all: bool = False,
) -> None:
    """精密仪器小窗点阵：3 行 × 10 点，每点代表 10% 周剩余。"""
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    dot = 4.0
    col_gap = 2.0
    row_gap = 2.5
    rows = [pv for pv in pools if pv.pool_id in ("codex", "gemini", "claude")][:3]
    total_h = len(rows) * dot + max(0, len(rows) - 1) * row_gap
    y0 = rect.top() + (rect.height() - total_h) / 2.0
    x0 = rect.left()

    ink = QColor("#161616")
    orange = QColor("#FF4F00")
    amber = QColor("#B86E00")
    muted = QColor("#9A958B")
    off_col = QColor("#CFCBC2")

    for ri, pv in enumerate(rows):
        y = y0 + ri * (dot + row_gap)
        n = 0 if pv.weekly_remain_pct is None else int(round(max(0.0, min(100.0, pv.weekly_remain_pct)) / 10.0))
        alert = (not dim_all) and pv.status in ("burst", "fast")
        warn = (not dim_all) and pv.status == "tight"
        col = orange if alert else (amber if warn else (muted if dim_all else ink))
        hollow = (not dim_all) and pv.status == "burst"
        for i in range(10):
            x = x0 + i * (dot + col_gap)
            cell = QRectF(x, y, dot, dot)
            if i >= n:
                p.setPen(Qt.NoPen)
                p.setBrush(off_col)
                p.drawEllipse(cell)
            elif hollow:
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(col, 1.0))
                p.drawEllipse(cell.adjusted(0.5, 0.5, -0.5, -0.5))
            else:
                p.setPen(Qt.NoPen)
                p.setBrush(col)
                p.drawEllipse(cell)

    p.restore()


def draw_instrument_scale(
    p: QPainter,
    rect: QRectF,
    pool: PoolView,
    dim_all: bool = False,
) -> None:
    """精密仪器水平刻度尺：周剩余条 + 5h 细条 + 11 刻度 + ▼ 时间基准标。"""
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    x0 = rect.left() + 1.0
    y0 = rect.top()
    w = max(20.0, rect.width() - 2.0)

    def x_of(pct: float) -> float:
        return x0 + w * max(0.0, min(100.0, pct)) / 100.0

    ink = QColor("#9A958B") if dim_all else QColor("#161616")
    orange = QColor("#FF4F00")
    amber = QColor("#B86E00")
    sub = QColor("#6E6B65")
    track = QColor("#DDD9D1")
    tick_col = QColor("#9A958B")

    # 轨道
    p.setPen(Qt.NoPen)
    p.setBrush(track)
    p.drawRect(QRectF(x0, y0 + 6.0, w, 6.0))

    # 周剩余主条
    if pool.weekly_remain_pct is not None:
        bar_w = max(0.0, x_of(pool.weekly_remain_pct) - x0)
        if pool.status == "burst" and not dim_all:
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor("#161616"), 1.0))
            if bar_w > 1.0:
                p.drawRect(QRectF(x0 + 0.5, y0 + 6.5, bar_w - 1.0, 5.0))
        else:
            p.setPen(Qt.NoPen)
            fill = (
                orange if (not dim_all and pool.status == "fast")
                else (amber if (not dim_all and pool.status == "tight") else ink)
            )
            p.setBrush(fill)
            p.drawRect(QRectF(x0, y0 + 6.0, bar_w, 6.0))

    # 5h 细条
    if pool.five_hour_remain_pct is not None:
        p.setPen(Qt.NoPen)
        h_col = orange if (not dim_all and pool.five_hour_remain_pct < 20.0) else sub
        p.setBrush(h_col)
        p.drawRect(QRectF(x0, y0 + 13.5, max(0.0, x_of(pool.five_hour_remain_pct) - x0), 1.6))

    # 11 刻度
    p.setPen(QPen(tick_col, 1.0))
    for i in range(11):
        tx = x_of(i * 10.0)
        major = (i % 5 == 0)
        p.drawLine(QPointF(tx, y0 + (15.5 if major else 17.5)), QPointF(tx, y0 + 21.0))

    # ▼ 匀速基准时间指针
    if pool.time_cursor_pct is not None:
        cx = x_of(pool.time_cursor_pct)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#161616"))
        p.drawPolygon(QPolygonF([
            QPointF(cx - 3.5, y0),
            QPointF(cx + 3.5, y0),
            QPointF(cx, y0 + 4.6),
        ]))

    p.restore()
