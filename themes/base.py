"""主题接口与共享设计令牌。"""
from __future__ import annotations

from abc import ABC, abstractmethod
import re
from typing import Optional

from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget

_RGBA_RE = re.compile(r"^rgba\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*([0-9.]+)\s*\)$", re.I)


def parse_color(value: str | QColor) -> QColor:
    """解析 #hex 或 CSS rgba(r,g,b,a) 字符串为 QColor（Qt 原生不支持 rgba 字符串）。"""
    if isinstance(value, QColor):
        return QColor(value)
    s = value.strip()
    m = _RGBA_RE.match(s)
    if m:
        r, g, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
        a = max(0, min(255, int(round(float(m.group(4)) * 255.0))))
        return QColor(r, g, b, a)
    return QColor(s)

POOL_COLORS = {
    "codex": "#34D961",
    "gemini": "#4AA8FF",
    "claude": "#F28C64",
}
CLAUDE_ICON_COLOR = "#E07A55"
FALLBACK_POOL_COLOR = "#A78BFA"


def pool_color(pool_id: str) -> str:
    return POOL_COLORS.get(pool_id, FALLBACK_POOL_COLOR)


class Theme(ABC):
    """只负责外观绘制与菜单样式，数据和状态统一由 WidgetViewModel 提供。"""

    id: str = ""
    label: str = ""
    is_instrument: bool = False
    is_clear_glass: bool = False

    # 几何参数
    pill_height: int = 34
    pill_radius: float = 17.0
    panel_radius: float = 28.0
    row_radius: float = 18.0
    shadow_pad: int = 16

    # 颜色
    text_main: str = "#FFFFFF"
    text_sub: str = "rgba(255,255,255,0.72)"
    text_faint: str = "rgba(255,255,255,0.50)"
    accent_red: str = "#FF6B61"
    accent_warn: str = "#F6C453"
    pin_active: str = "#34D961"
    pin_inactive: str = "rgba(255,255,255,0.55)"
    divider_color: str = "rgba(255,255,255,0.12)"
    spark_median_color: str = "rgba(255,255,255,0.28)"

    # 字体
    font_families: tuple[str, ...] = (
        "Segoe UI Variable Display",
        "Segoe UI Variable Text",
        "Segoe UI",
        "Microsoft YaHei UI",
        "Microsoft YaHei",
    )

    @abstractmethod
    def paint_shell(
        self,
        painter: QPainter,
        widget: QWidget,
        rect: QRectF,
        radius: float,
    ) -> None:
        """绘制小窗胶囊或展开面板的外壳（含阴影边缘留白之外的圆角本体）。"""

    @abstractmethod
    def paint_row_bg(
        self,
        painter: QPainter,
        rect: QRectF,
        alert: bool,
        hovered: bool,
        expanded: bool,
    ) -> None:
        """绘制单个池子行的背景与描边。"""

    @abstractmethod
    def menu_qss(self) -> str:
        """返回适配当前风格的 QMenu QSS。"""

    def icon_mono_color(self, alert: bool, warn: bool = False) -> Optional[QColor]:
        """玻璃风格返回 None（使用彩色品牌图标），精密仪器返回单色。"""
        return None
