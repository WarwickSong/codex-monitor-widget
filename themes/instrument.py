"""精密仪器主题：暖灰浅底 + 等宽数字 + 橙色警示 + 点阵/刻度尺。"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from themes.base import Theme


class InstrumentTheme(Theme):
    id = "instrument"
    label = "精密仪器"
    is_instrument = True
    is_clear_glass = False

    pill_height = 32
    pill_radius = 8.0
    panel_radius = 10.0
    row_radius = 6.0
    shadow_pad = 14

    text_main = "#161616"
    text_sub = "#6E6B65"
    text_faint = "#8A857C"
    accent_red = "#FF4F00"
    accent_warn = "#B86E00"
    pin_active = "#FF4F00"
    pin_inactive = "#6E6B65"
    divider_color = "#CFCBC2"
    spark_median_color = "#9A958B"

    font_families = ("Cascadia Mono", "JetBrains Mono", "Consolas", "Microsoft YaHei UI")

    def paint_shell(self, painter: QPainter, widget: QWidget, rect: QRectF, radius: float) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        for spread, alpha in ((11.0, 6), (8.0, 9), (5.5, 13), (3.5, 17), (1.8, 22), (0.8, 26)):
            srect = rect.adjusted(-spread * 0.45, spread * 0.20, spread * 0.45, spread * 0.6)
            sp = QPainterPath()
            sp.addRoundedRect(srect, radius + spread * 0.2, radius + spread * 0.2)
            painter.fillPath(sp, QColor(0, 0, 0, alpha))

        painter.fillPath(path, QColor("#ECEAE4"))

        # 顶部 1px 内高光
        painter.save()
        painter.setClipPath(path)
        painter.setPen(QPen(QColor(255, 255, 255, 180), 1.0))
        painter.drawLine(QPointF(rect.left() + radius, rect.top() + 0.5),
                         QPointF(rect.right() - radius, rect.top() + 0.5))
        painter.restore()

        painter.setPen(QPen(QColor("#CFCBC2"), 1.0))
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
        if not (hovered or expanded):
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(rect, self.row_radius, self.row_radius)
        painter.fillPath(path, QColor("#E2DFD8"))
        painter.restore()

    def menu_qss(self) -> str:
        return """
QMenu {
    background: #ECEAE4;
    color: #161616;
    border: 1px solid #CFCBC2;
    border-radius: 8px;
    padding: 4px;
    font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei UI";
    font-size: 12px;
}
QMenu::item {
    padding: 6px 22px 6px 28px;
    border-radius: 4px;
}
QMenu::item:selected {
    background: #DDD9D1;
}
QMenu::separator {
    height: 1px;
    background: #CFCBC2;
    margin: 4px 8px;
}
QMenu::indicator {
    width: 14px;
    height: 14px;
    left: 8px;
}
"""

    def icon_mono_color(self, alert: bool, warn: bool = False) -> Optional[QColor]:
        if alert:
            return QColor("#FF4F00")
        if warn:
            return QColor("#B86E00")
        return QColor("#161616")
