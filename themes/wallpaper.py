"""桌面壁纸读取、预烘焙边缘填充高斯模糊与高 DPI 切片绘制（供透明玻璃主题使用）。"""
from __future__ import annotations

import ctypes
import os
import time
from pathlib import Path
from typing import Dict, Optional, Tuple

from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPixmap, QScreen
from PySide6.QtWidgets import QApplication, QGraphicsBlurEffect, QGraphicsPixmapItem, QGraphicsScene, QWidget

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None

SPI_GETDESKWALLPAPER = 0x0073
BLUR_RADIUS = 36
EDGE_PAD = 48
STAT_INTERVAL_SEC = 5.0


def current_wallpaper_info() -> Tuple[Optional[Path], str, str]:
    """返回 (壁纸路径, WallpaperStyle, TileWallpaper)。"""
    style, tile = "10", "0"
    path: Optional[Path] = None
    try:
        buf = ctypes.create_unicode_buffer(512)
        if ctypes.windll.user32.SystemParametersInfoW(SPI_GETDESKWALLPAPER, 512, buf, 0):
            if buf.value:
                path = Path(buf.value)
    except Exception:
        pass
    if winreg is not None:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop") as key:
                try:
                    style = str(winreg.QueryValueEx(key, "WallpaperStyle")[0])
                except OSError:
                    pass
                try:
                    tile = str(winreg.QueryValueEx(key, "TileWallpaper")[0])
                except OSError:
                    pass
        except OSError:
            pass
    if path is None or not path.is_file():
        appdata = os.environ.get("APPDATA")
        if appdata:
            tc = Path(appdata) / "Microsoft" / "Windows" / "Themes" / "TranscodedWallpaper"
            if tc.is_file():
                path = tc
    return path, style, tile


def fit_wallpaper(src: QImage, target_w: int, target_h: int, style: str = "10", tile: str = "0") -> QImage:
    """按 Windows 壁纸模式将原图适配到目标物理分辨率。"""
    out = QImage(target_w, target_h, QImage.Format_RGB32)
    out.fill(QColor("#14151c"))
    p = QPainter(out)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)

    if tile == "1":
        for y in range(0, target_h, max(1, src.height())):
            for x in range(0, target_w, max(1, src.width())):
                p.drawImage(x, y, src)
    elif style == "2":  # Stretch
        p.drawImage(QRect(0, 0, target_w, target_h), src)
    elif style == "6":  # Fit
        scaled = src.scaled(target_w, target_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        p.drawImage((target_w - scaled.width()) // 2, (target_h - scaled.height()) // 2, scaled)
    elif style == "0":  # Center
        p.drawImage((target_w - src.width()) // 2, (target_h - src.height()) // 2, src)
    else:  # Fill ("10") / Span ("22")
        scaled = src.scaled(target_w, target_h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        sx = (scaled.width() - target_w) // 2
        sy = (scaled.height() - target_h) // 2
        p.drawImage(QRect(0, 0, target_w, target_h), scaled, QRect(sx, sy, target_w, target_h))

    p.end()
    return out


def _estimate_luminance(img: QImage) -> float:
    tiny = img.scaled(32, 18, Qt.IgnoreAspectRatio, Qt.FastTransformation)
    total = 0.0
    count = tiny.width() * tiny.height()
    if count <= 0:
        return 64.0
    for y in range(tiny.height()):
        for x in range(tiny.width()):
            c = tiny.pixelColor(x, y)
            total += 0.2126 * c.red() + 0.7152 * c.green() + 0.0722 * c.blue()
    return total / count


def _pad_edges(fitted: QImage, pad: int) -> QImage:
    """向外复制四条 1px 边缘，防止高斯模糊在屏幕边角渗入透明色。"""
    w, h = fitted.width(), fitted.height()
    padded = QImage(w + 2 * pad, h + 2 * pad, QImage.Format_ARGB32_Premultiplied)
    padded.fill(QColor("#14151c"))
    p = QPainter(padded)
    p.drawImage(pad, pad, fitted)
    p.drawImage(QRect(pad, 0, w, pad), fitted, QRect(0, 0, w, 1))
    p.drawImage(QRect(pad, pad + h, w, pad), fitted, QRect(0, h - 1, w, 1))
    p.drawImage(QRect(0, pad, pad, h), fitted, QRect(0, 0, 1, h))
    p.drawImage(QRect(pad + w, pad, pad, h), fitted, QRect(w - 1, 0, 1, h))
    # 四角纯色
    p.fillRect(0, 0, pad, pad, fitted.pixelColor(0, 0))
    p.fillRect(pad + w, 0, pad, pad, fitted.pixelColor(w - 1, 0))
    p.fillRect(0, pad + h, pad, pad, fitted.pixelColor(0, h - 1))
    p.fillRect(pad + w, pad + h, pad, pad, fitted.pixelColor(w - 1, h - 1))
    p.end()
    return padded


class WallpaperBlurCache:
    """按屏幕缓存预烘焙的模糊壁纸，避免拖动窗口时反复做高斯模糊。"""

    def __init__(self) -> None:
        self._cache: Dict[str, Tuple[tuple, QPixmap, float]] = {}
        self._last_stat_at: float = 0.0
        self._last_info: Tuple[Optional[Path], str, str, int] = (None, "10", "0", 0)

    def load_image(self, path: Optional[Path]) -> Optional[QImage]:
        if path is None or not path.is_file():
            return None
        img = QImage(str(path))
        return None if img.isNull() else img

    def bake_image(
        self,
        src: QImage,
        phys_w: int,
        phys_h: int,
        dpr: float,
        style: str = "10",
        tile: str = "0",
        radius: int = BLUR_RADIUS,
    ) -> Tuple[QPixmap, float]:
        fitted = fit_wallpaper(src, phys_w, phys_h, style=style, tile=tile)
        avg_lum = _estimate_luminance(fitted)
        pad = max(16, EDGE_PAD)
        padded = _pad_edges(fitted, pad)

        scene = QGraphicsScene(0, 0, padded.width(), padded.height())
        item = QGraphicsPixmapItem(QPixmap.fromImage(padded))
        eff = QGraphicsBlurEffect()
        eff.setBlurRadius(radius)
        item.setGraphicsEffect(eff)
        scene.addItem(item)

        out = QImage(phys_w, phys_h, QImage.Format_ARGB32_Premultiplied)
        out.fill(QColor("#14151c"))
        p = QPainter(out)
        scene.render(
            p,
            QRectF(0, 0, phys_w, phys_h),
            QRectF(pad, pad, phys_w, phys_h),
        )
        p.end()

        pm = QPixmap.fromImage(out)
        pm.setDevicePixelRatio(dpr)
        return pm, avg_lum

    def _poll_info(self) -> Tuple[Optional[Path], str, str, int]:
        now = time.monotonic()
        if now - self._last_stat_at >= STAT_INTERVAL_SEC or self._last_stat_at == 0.0:
            path, style, tile = current_wallpaper_info()
            mtime = 0
            if path is not None:
                try:
                    mtime = path.stat().st_mtime_ns
                except OSError:
                    mtime = 0
            self._last_info = (path, style, tile, mtime)
            self._last_stat_at = now
        return self._last_info

    def get_for_screen(self, screen: QScreen) -> Optional[Tuple[QPixmap, float]]:
        path, style, tile, mtime = self._poll_info()
        if path is None:
            return None
        dpr = max(1.0, float(screen.devicePixelRatio()))
        geo = screen.geometry()
        pw = max(1, int(round(geo.width() * dpr)))
        ph = max(1, int(round(geo.height() * dpr)))
        key = (str(path), mtime, pw, ph, round(dpr, 2), style, tile)
        screen_key = screen.name() or f"{geo.x()},{geo.y()},{geo.width()}x{geo.height()}"
        cached = self._cache.get(screen_key)
        if cached and cached[0] == key:
            return cached[1], cached[2]
        src = self.load_image(path)
        if src is None:
            return None
        pm, lum = self.bake_image(src, pw, ph, dpr=dpr, style=style, tile=tile)
        self._cache[screen_key] = (key, pm, lum)
        return pm, lum

    def paint_blurred_backdrop(
        self,
        painter: QPainter,
        widget: QWidget,
        local_rect: QRectF,
        clip_path: QPainterPath,
    ) -> Optional[float]:
        """将当前窗口背后的模糊壁纸切片绘入 clip_path，返回背景平均亮度(0..255)。"""
        center_global = widget.mapToGlobal(local_rect.center().toPoint())
        screen = QApplication.screenAt(center_global) or QApplication.primaryScreen()
        if screen is None:
            return None
        res = self.get_for_screen(screen)
        if res is None:
            return None
        pm, avg_lum = res
        dpr = max(1.0, float(screen.devicePixelRatio()))
        top_left_global = widget.mapToGlobal(QPoint(int(round(local_rect.left())), int(round(local_rect.top()))))
        sgeo = screen.geometry()
        # QPainter.drawPixmap(target_logical, pixmap, source_physical) 的源矩形始终使用物理像素
        sx = (top_left_global.x() - sgeo.x()) * dpr
        sy = (top_left_global.y() - sgeo.y()) * dpr
        sw = local_rect.width() * dpr
        sh = local_rect.height() * dpr

        painter.save()
        painter.setClipPath(clip_path)
        painter.drawPixmap(local_rect, pm, QRectF(sx, sy, sw, sh))
        painter.restore()
        return avg_lum


SHARED_WALLPAPER_CACHE = WallpaperBlurCache()
