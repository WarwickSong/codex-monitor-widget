"""液态玻璃主题：深色玻璃（默认、稳健）与透明玻璃（壁纸模糊切片）。"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import QWidget

from themes.base import Theme
from themes.live_backdrop import SHARED_LIVE_BACKDROP, clear_glass_scrim_alpha
from themes.wallpaper import SHARED_WALLPAPER_CACHE


def _glass_menu_qss(dark: bool) -> str:
    bg = "rgba(20, 20, 28, 0.94)" if dark else "rgba(28, 28, 40, 0.90)"
    border = "rgba(255, 255, 255, 0.16)" if dark else "rgba(255, 255, 255, 0.28)"
    return f"""
QMenu {{
    background: {bg};
    color: #FFFFFF;
    border: 1px solid {border};
    border-radius: 14px;
    padding: 6px;
    font-family: "Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei";
    font-size: 13px;
}}
QMenu::item {{
    padding: 6px 22px 6px 28px;
    border-radius: 8px;
}}
QMenu::item:selected {{
    background: rgba(255, 255, 255, 0.14);
}}
QMenu::separator {{
    height: 1px;
    background: rgba(255, 255, 255, 0.14);
    margin: 5px 10px;
}}
QMenu::indicator {{
    width: 14px;
    height: 14px;
    left: 8px;
}}
"""


def _paint_soft_shadow(painter: QPainter, rect: QRectF, radius: float, max_alpha: int = 26) -> None:
    for spread, frac in ((12.0, 0.22), (9.0, 0.34), (6.5, 0.48), (4.5, 0.64), (2.5, 0.80), (1.0, 1.0)):
        srect = rect.adjusted(-spread * 0.45, spread * 0.20, spread * 0.45, spread * 0.62)
        sp = QPainterPath()
        sp.addRoundedRect(srect, radius + spread * 0.28, radius + spread * 0.28)
        painter.fillPath(sp, QColor(0, 0, 0, max(1, int(round(max_alpha * frac)))))


class DarkGlassTheme(Theme):
    id = "dark_glass"
    label = "深色玻璃"
    is_instrument = False
    is_clear_glass = False

    def paint_shell(self, painter: QPainter, widget: QWidget, rect: QRectF, radius: float) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        _paint_soft_shadow(painter, rect, radius, max_alpha=28)

        # 主体深色玻璃底色
        painter.fillPath(path, QColor(15, 16, 23, 232))

        # 垂直光泽渐变
        sheen = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        sheen.setColorAt(0.0, QColor(255, 255, 255, 20))
        sheen.setColorAt(0.55, QColor(255, 255, 255, 5))
        sheen.setColorAt(1.0, QColor(255, 255, 255, 2))
        painter.fillPath(path, sheen)

        # 左上高光晕
        glow = QRadialGradient(
            QPointF(rect.left() + rect.width() * 0.18, rect.top()),
            max(rect.width(), rect.height()) * 0.78,
        )
        glow.setColorAt(0.0, QColor(255, 255, 255, 22))
        glow.setColorAt(0.55, QColor(255, 255, 255, 0))
        painter.fillPath(path, glow)

        # 对角线玻璃高光描边
        border_grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        border_grad.setColorAt(0.0, QColor(255, 255, 255, 96))
        border_grad.setColorAt(0.35, QColor(255, 255, 255, 16))
        border_grad.setColorAt(0.68, QColor(255, 255, 255, 8))
        border_grad.setColorAt(1.0, QColor(255, 255, 255, 48))
        painter.setPen(QPen(border_grad, 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)

        painter.restore()

    def paint_row_bg(
        self,
        painter: QPainter,
        rect: QRectF,
        alert: bool,
        hovered: bool,
        expanded: bool,
    ) -> None:
        if not (alert or hovered or expanded):
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(rect, self.row_radius, self.row_radius)
        if alert:
            painter.fillPath(path, QColor(255, 72, 60, 44 if not hovered else 58))
            painter.setPen(QPen(QColor(255, 140, 130, 108), 0.75))
            painter.drawPath(path)
        else:
            painter.fillPath(path, QColor(255, 255, 255, 20 if hovered else 12))
        painter.restore()

    def menu_qss(self) -> str:
        return _glass_menu_qss(dark=True)


class ClearGlassTheme(Theme):
    id = "clear_glass"
    label = "透明玻璃"
    is_instrument = False
    is_clear_glass = True
    accent_red = "#FF867C"

    def paint_shell(self, painter: QPainter, widget: QWidget, rect: QRectF, radius: float) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        bake_mode = SHARED_LIVE_BACKDROP.bake_mode(widget)
        if bake_mode == "shadow":
            _paint_soft_shadow(painter, rect, radius, max_alpha=24)
            painter.restore()
            return

        if bake_mode != "overlay":
            _paint_soft_shadow(painter, rect, radius, max_alpha=24)

            # 优先使用实时背后窗口穿透模糊；首帧未就绪或锁屏时回退到壁纸模糊/半透明深色玻璃
            avg_lum = SHARED_LIVE_BACKDROP.paint_for_widget(painter, widget, path)
            if avg_lum is None:
                avg_lum = SHARED_WALLPAPER_CACHE.paint_blurred_backdrop(painter, widget, rect, path)
            if avg_lum is None:
                painter.fillPath(path, QColor(20, 22, 32, 200))
            else:
                # 亮背景自动加深遮罩以保证白字清晰
                painter.fillPath(path, QColor(14, 14, 24, clear_glass_scrim_alpha(avg_lum)))

        # 顶→底玻璃光泽
        sheen = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        sheen.setColorAt(0.0, QColor(255, 255, 255, 44))
        sheen.setColorAt(1.0, QColor(255, 255, 255, 12))
        painter.fillPath(path, sheen)

        # 左上折射高光
        glow = QRadialGradient(
            QPointF(rect.left() + rect.width() * 0.18, rect.top()),
            max(rect.width(), rect.height()) * 0.75,
        )
        glow.setColorAt(0.0, QColor(255, 255, 255, 50))
        glow.setColorAt(0.55, QColor(255, 255, 255, 0))
        painter.fillPath(path, glow)

        # 更亮的边缘折射描边
        border_grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        border_grad.setColorAt(0.0, QColor(255, 255, 255, 188))
        border_grad.setColorAt(0.34, QColor(255, 255, 255, 24))
        border_grad.setColorAt(0.66, QColor(255, 255, 255, 10))
        border_grad.setColorAt(1.0, QColor(255, 255, 255, 108))
        painter.setPen(QPen(border_grad, 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)

        painter.restore()

    def paint_row_bg(
        self,
        painter: QPainter,
        rect: QRectF,
        alert: bool,
        hovered: bool,
        expanded: bool,
    ) -> None:
        if not (alert or hovered or expanded):
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(rect, self.row_radius, self.row_radius)
        if alert:
            painter.fillPath(path, QColor(255, 72, 60, 62 if not hovered else 76))
            painter.setPen(QPen(QColor(255, 150, 140, 140), 0.75))
            painter.drawPath(path)
        else:
            painter.fillPath(path, QColor(255, 255, 255, 28 if hovered else 18))
        painter.restore()

    def menu_qss(self) -> str:
        return _glass_menu_qss(dark=False)
