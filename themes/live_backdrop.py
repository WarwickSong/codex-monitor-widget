"""透明玻璃背后窗口穿透模糊：按需合并抓屏 + 后台金字塔模糊 + 拖动整屏切片。

工作原理：
1. 启用「透明玻璃」时，对小窗与展开面板调用 SetWindowDisplayAffinity(..., WDA_EXCLUDEFROMCAPTURE)，
   使系统屏幕捕获跳过悬浮窗自身（副作用：启用透明玻璃期间，系统截图里拍不到悬浮窗；切换回深色玻璃或
   精密仪器时立即恢复 WDA_NONE）。
2. 静止/悬停时：后台守护线程按事件驱动刷新（前台窗口变化、展开/缩放、拖动结束立即抓一次；
   静止待机时降频检查），且小窗与展开面板合并为单次联合外接矩形 BitBlt，
   在后台线程直接对 QImage 做双级降采样金字塔模糊（主线程零阻塞）。
3. 拖动时：按下开始拖动的瞬间拍一次整屏并做极速模糊，整段拖动过程 0 次 BitBlt，
   每帧直接按当前坐标切片绘制并计算局部亮度，做到满帧跟手、无拖影。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading
import time
import weakref
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import QObject, QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPixmap, QRegion
from PySide6.QtWidgets import QWidget

WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011
SRCCOPY = 0x00CC0020
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
MONITOR_DEFAULTTONEAREST = 0x00000002

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

BLUR_DOWNSCALE = 6.0
BLUR_MIDSCALE = 14.0
BLEED_PHYS = 24
DRAG_PAD_PX = 32
IDLE_POLL_COLLAPSED_SEC = 1.5
IDLE_POLL_EXPANDED_SEC = 0.45


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", wt.RECT),
        ("rcWork", wt.RECT),
        ("dwFlags", wt.DWORD),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", wt.LONG),
        ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


def set_exclude_from_capture(widget: QWidget, exclude: bool) -> bool:
    """开启或关闭窗口在系统屏幕捕获中的隐身状态。"""
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return False
        flag = WDA_EXCLUDEFROMCAPTURE if exclude else WDA_NONE
        return bool(ctypes.windll.user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd), flag))
    except Exception:
        return False


def get_window_phys_rect(hwnd: int) -> Optional[Tuple[int, int, int, int]]:
    try:
        r = wt.RECT()
        if not ctypes.windll.user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r)):
            return None
        w = r.right - r.left
        h = r.bottom - r.top
        if w <= 2 or h <= 2:
            return None
        return r.left, r.top, w, h
    except Exception:
        return None


def _virtual_screen_rect() -> Tuple[int, int, int, int]:
    u32 = ctypes.windll.user32
    vx = int(u32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    vy = int(u32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    vw = int(u32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    vh = int(u32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    if vw <= 0 or vh <= 0:
        return 0, 0, 2560, 1600
    return vx, vy, vw, vh


def get_cursor_phys_pos() -> Optional[Tuple[int, int]]:
    try:
        pt = wt.POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return int(pt.x), int(pt.y)
    except Exception:
        pass
    return None


def get_monitor_work_phys_rect(x: int, y: int) -> Tuple[int, int, int, int]:
    """返回包含物理坐标 (x, y) 的显示器工作区 (left, top, right, bottom)。"""
    try:
        u32 = ctypes.windll.user32
        u32.MonitorFromPoint.restype = ctypes.c_void_p
        mon = u32.MonitorFromPoint(wt.POINT(int(x), int(y)), MONITOR_DEFAULTTONEAREST)
        if mon:
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            if u32.GetMonitorInfoW(ctypes.c_void_p(mon), ctypes.byref(mi)):
                w = mi.rcWork
                return int(w.left), int(w.top), int(w.right), int(w.bottom)
    except Exception:
        pass
    vx, vy, vw, vh = _virtual_screen_rect()
    return vx, vy, vx + vw, vy + vh


class LayeredDragSurface:
    """可复用的零拷贝 DIBSection 离屏表面，用于原子 UpdateLayeredWindow 提交。"""

    def __init__(self, width: int, height: int, dpr: float) -> None:
        self.width = int(width)
        self.height = int(height)
        self.dpr = float(dpr)
        self._hdc_mem = 0
        self._hbmp = 0
        self._old_obj = 0
        self._dib_arr = None
        self.qimg: Optional[QImage] = None

        u32 = ctypes.windll.user32
        g32 = ctypes.windll.gdi32
        u32.GetDC.restype = ctypes.c_void_p
        g32.CreateCompatibleDC.restype = ctypes.c_void_p
        g32.CreateDIBSection.restype = ctypes.c_void_p
        g32.SelectObject.restype = ctypes.c_void_p

        hdc_scr = u32.GetDC(None)
        if not hdc_scr:
            return
        try:
            self._hdc_mem = g32.CreateCompatibleDC(ctypes.c_void_p(hdc_scr))
            if not self._hdc_mem:
                return
            bih = _BITMAPINFOHEADER(
                ctypes.sizeof(_BITMAPINFOHEADER),
                self.width,
                -self.height,  # 顶向下 32 位 DIB
                1,
                32,
                0,
                self.width * self.height * 4,
                0,
                0,
                0,
                0,
            )
            bits = ctypes.c_void_p()
            self._hbmp = g32.CreateDIBSection(
                ctypes.c_void_p(self._hdc_mem),
                ctypes.byref(bih),
                0,
                ctypes.byref(bits),
                None,
                0,
            )
            if not self._hbmp or not bits.value:
                self.release()
                return
            self._old_obj = g32.SelectObject(ctypes.c_void_p(self._hdc_mem), ctypes.c_void_p(self._hbmp))
            self._dib_arr = (ctypes.c_ubyte * (self.width * self.height * 4)).from_address(bits.value)
            self.qimg = QImage(
                self._dib_arr,
                self.width,
                self.height,
                self.width * 4,
                QImage.Format_ARGB32_Premultiplied,
            )
            self.qimg.setDevicePixelRatio(self.dpr)
        finally:
            u32.ReleaseDC(None, ctypes.c_void_p(hdc_scr))

    @property
    def valid(self) -> bool:
        return self.qimg is not None and bool(self._hdc_mem) and bool(self._hbmp)

    def matches(self, width: int, height: int, dpr: float) -> bool:
        return (
            self.valid
            and self.width == int(width)
            and self.height == int(height)
            and abs(self.dpr - float(dpr)) < 1e-3
        )

    def commit(self, hwnd: int, phys_x: int, phys_y: int, opacity: float = 1.0) -> bool:
        if not self.valid or not hwnd:
            return False
        u32 = ctypes.windll.user32
        u32.GetDC.restype = ctypes.c_void_p
        hdc_scr = u32.GetDC(None)
        if not hdc_scr:
            return False
        try:
            alpha = max(0, min(255, int(round(opacity * 255.0))))
            pt_dst = wt.POINT(int(phys_x), int(phys_y))
            sz = wt.SIZE(self.width, self.height)
            pt_src = wt.POINT(0, 0)
            bf = _BLENDFUNCTION(AC_SRC_OVER, 0, alpha, AC_SRC_ALPHA)
            ok = u32.UpdateLayeredWindow(
                ctypes.c_void_p(hwnd),
                ctypes.c_void_p(hdc_scr),
                ctypes.byref(pt_dst),
                ctypes.byref(sz),
                ctypes.c_void_p(self._hdc_mem),
                ctypes.byref(pt_src),
                0,
                ctypes.byref(bf),
                ULW_ALPHA,
            )
            return bool(ok)
        except Exception:
            return False
        finally:
            u32.ReleaseDC(None, ctypes.c_void_p(hdc_scr))

    def release(self) -> None:
        # 必须先释放引用 DIB 内存的 QImage 与 c_ubyte 数组，再销毁 GDI 位图
        self.qimg = None
        self._dib_arr = None
        g32 = ctypes.windll.gdi32
        if self._old_obj and self._hdc_mem:
            g32.SelectObject(ctypes.c_void_p(self._hdc_mem), ctypes.c_void_p(self._old_obj))
            self._old_obj = 0
        if self._hbmp:
            g32.DeleteObject(ctypes.c_void_p(self._hbmp))
            self._hbmp = 0
        if self._hdc_mem:
            g32.DeleteDC(ctypes.c_void_p(self._hdc_mem))
            self._hdc_mem = 0


def capture_screen_bgra(x: int, y: int, w: int, h: int) -> Optional[bytes]:
    """线程安全地用 Win32 BitBlt 截取物理屏幕矩形，返回 32 位 BGRA 字节串。"""
    if w <= 0 or h <= 0:
        return None
    u32 = ctypes.windll.user32
    g32 = ctypes.windll.gdi32
    hdc_scr = u32.GetDC(0)
    if not hdc_scr:
        return None
    hdc_mem = 0
    hbmp = 0
    old_obj = 0
    try:
        hdc_mem = g32.CreateCompatibleDC(hdc_scr)
        if not hdc_mem:
            return None
        bih = _BITMAPINFOHEADER(
            ctypes.sizeof(_BITMAPINFOHEADER),
            w,
            -h,  # 顶向下 DIB
            1,
            32,
            0,
            w * h * 4,
            0,
            0,
            0,
            0,
        )
        bits = ctypes.c_void_p()
        hbmp = g32.CreateDIBSection(hdc_mem, ctypes.byref(bih), 0, ctypes.byref(bits), None, 0)
        if not hbmp or not bits.value:
            return None
        old_obj = g32.SelectObject(hdc_mem, hbmp)
        if not g32.BitBlt(hdc_mem, 0, 0, w, h, hdc_scr, x, y, SRCCOPY):
            return None
        return ctypes.string_at(bits, w * h * 4)
    except Exception:
        return None
    finally:
        if old_obj and hdc_mem:
            g32.SelectObject(hdc_mem, old_obj)
        if hbmp:
            g32.DeleteObject(hbmp)
        if hdc_mem:
            g32.DeleteDC(hdc_mem)
        u32.ReleaseDC(0, hdc_scr)


def _pad_small(img: QImage, pad: int) -> QImage:
    w, h = img.width(), img.height()
    out = QImage(w + 2 * pad, h + 2 * pad, QImage.Format_ARGB32_Premultiplied)
    out.fill(QColor("#14151c"))
    p = QPainter(out)
    p.drawImage(pad, pad, img)
    p.drawImage(QRect(pad, 0, w, pad), img, QRect(0, 0, w, 1))
    p.drawImage(QRect(pad, pad + h, w, pad), img, QRect(0, h - 1, w, 1))
    p.drawImage(QRect(0, pad, pad, h), img, QRect(0, 0, 1, h))
    p.drawImage(QRect(pad + w, pad, pad, h), img, QRect(w - 1, 0, 1, h))
    p.fillRect(0, 0, pad, pad, img.pixelColor(0, 0))
    p.fillRect(pad + w, 0, pad, pad, img.pixelColor(w - 1, 0))
    p.fillRect(0, pad + h, pad, pad, img.pixelColor(0, h - 1))
    p.fillRect(pad + w, pad + h, pad, pad, img.pixelColor(w - 1, h - 1))
    p.end()
    return out


def _avg_luminance(img: QImage) -> float:
    tiny = img.scaled(16, 16, Qt.IgnoreAspectRatio, Qt.FastTransformation)
    tot = 0.0
    n = tiny.width() * tiny.height()
    if n <= 0:
        return 64.0
    for y in range(tiny.height()):
        for x in range(tiny.width()):
            c = tiny.pixelColor(x, y)
            tot += 0.2126 * c.red() + 0.7152 * c.green() + 0.0722 * c.blue()
    return tot / n


def _foreground_sig() -> Optional[Tuple[int, int, int, int, int]]:
    try:
        fg = int(ctypes.windll.user32.GetForegroundWindow() or 0)
        if not fg:
            return None
        r = get_window_phys_rect(fg)
        if r is None:
            return (fg, 0, 0, 0, 0)
        return (fg, r[0], r[1], r[2], r[3])
    except Exception:
        return None


def _is_zero_frame(buf: bytes) -> bool:
    return buf[:64] == b"\x00" * 64 and not any(buf[::4096])


def _pyramid_blur_image(raw: QImage, cw: int, ch: int) -> QImage:
    """双级降采样 + 平滑上采样金字塔模糊（纯 QImage，可安全在后台线程执行）。"""
    sw = max(4, int(round(cw / BLUR_DOWNSCALE)))
    sh = max(4, int(round(ch / BLUR_DOWNSCALE)))
    mw = max(4, int(round(cw / BLUR_MIDSCALE)))
    mh = max(4, int(round(ch / BLUR_MIDSCALE)))
    s1 = raw.scaled(sw, sh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    s2 = s1.scaled(mw, mh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    return s2.scaled(sw, sh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)


def fast_blur_bgra_image(
    buf: bytes,
    cw: int,
    ch: int,
    pad_x: int,
    pad_y: int,
    rw: int,
    rh: int,
) -> Optional[Tuple[QImage, float]]:
    """线程安全：将 BGRA 字节做快速金字塔模糊并裁回窗口区域，返回 (QImage, 平均亮度)。"""
    if not buf or cw <= 2 or ch <= 2 or rw <= 2 or rh <= 2 or len(buf) < cw * ch * 4:
        return None
    raw = QImage(buf, cw, ch, cw * 4, QImage.Format_RGB32)
    blurred = _pyramid_blur_image(raw, cw, ch)
    sw, sh = blurred.width(), blurred.height()
    sx = pad_x * (sw / cw)
    sy = pad_y * (sh / ch)
    src_w = max(1.0, rw * (sw / cw))
    src_h = max(1.0, rh * (sh / ch))
    tw = max(4, int(round(rw / BLUR_DOWNSCALE)))
    th = max(4, int(round(rh / BLUR_DOWNSCALE)))

    out = QImage(tw, th, QImage.Format_ARGB32_Premultiplied)
    out.fill(QColor("#14151c"))
    p = QPainter(out)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    p.drawImage(QRectF(0.0, 0.0, float(tw), float(th)), blurred, QRectF(sx, sy, src_w, src_h))
    p.end()
    lum = _avg_luminance(out)
    return out, lum


def clear_glass_scrim_alpha(avg_lum: float) -> int:
    """根据背景亮度计算透明玻璃暗色遮罩透明度（亮背景自动加深）。"""
    alpha = int(round(78 + max(0.0, avg_lum - 85.0) * 0.48))
    return max(78, min(158, alpha))


def _local_luminance(lum_img: QImage, x0: int, y0: int, w: int, h: int, vx: int, vy: int, vw: int, vh: int) -> float:
    lw, lh = lum_img.width(), lum_img.height()
    if lw <= 0 or lh <= 0 or vw <= 0 or vh <= 0:
        return 64.0
    ix0 = max(0, min(lw - 1, int(((x0 - vx) / vw) * lw)))
    iy0 = max(0, min(lh - 1, int(((y0 - vy) / vh) * lh)))
    ix1 = max(ix0 + 1, min(lw, int(((x0 + w - vx) / vw) * lw) + 1))
    iy1 = max(iy0 + 1, min(lh, int(((y0 + h - vy) / vh) * lh) + 1))
    step_x = max(1, (ix1 - ix0) // 6)
    step_y = max(1, (iy1 - iy0) // 4)
    tot = 0.0
    cnt = 0
    for yy in range(iy0, iy1, step_y):
        for xx in range(ix0, ix1, step_x):
            c = lum_img.pixelColor(xx, yy)
            tot += 0.2126 * c.red() + 0.7152 * c.green() + 0.0722 * c.blue()
            cnt += 1
    return (tot / cnt) if cnt > 0 else 64.0


def blur_bgra_frame(
    buf: bytes,
    cw: int,
    ch: int,
    pad_x: int,
    pad_y: int,
    rw: int,
    rh: int,
) -> Optional[Tuple[QPixmap, float]]:
    """GUI 线程兼容封装：返回 (QPixmap, 平均亮度)。"""
    res = fast_blur_bgra_image(buf, cw, ch, pad_x, pad_y, rw, rh)
    if res is None:
        return None
    img, lum = res
    return QPixmap.fromImage(img), lum


class LiveBackdropManager(QObject):
    """管理透明玻璃主题下的窗口捕获排除、按需合并抓屏与拖动整屏切片。"""

    frame_captured = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self._widgets: Dict[int, weakref.ReferenceType[QWidget]] = {}
        self._targets: Dict[int, Tuple[int, bool]] = {}  # wid -> (hwnd, should_capture)
        self._affinity: Dict[int, Tuple[int, bool]] = {}  # wid -> (hwnd, excluded)
        self._lock = threading.Lock()
        self._frames: Dict[int, Tuple[QPixmap, float]] = {}
        self._drag_snapshot: Optional[Tuple[QImage, QImage, int, int, int, int, int]] = None
        self._smooth_drag_lum: Dict[int, float] = {}
        self._paint_override: Dict[int, Tuple[int, int, int, int]] = {}
        self._drag_surfaces: Dict[int, LayeredDragSurface] = {}
        self._bake_mode: Dict[int, str] = {}
        self._drag_layers: Dict[int, Tuple[QImage, QImage, QPainterPath, int, int, float]] = {}
        self._dragging = False
        self._last_fg_sig: Optional[Tuple[int, int, int, int, int]] = None
        self._last_capture_at = 0.0
        self._last_union_sig: Optional[tuple] = None
        self._enabled = False
        self._urgent = False
        self._stopped = False
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.frame_captured.connect(self._on_frame_captured)

    @property
    def is_dragging(self) -> bool:
        return self._dragging

    def bake_mode(self, widget: QWidget) -> Optional[str]:
        return self._bake_mode.get(id(widget))

    def invalidate_drag_overlays(self) -> None:
        self._drag_layers.clear()

    def _release_drag_surfaces(self) -> None:
        for surf in self._drag_surfaces.values():
            surf.release()
        self._drag_surfaces.clear()
        self._paint_override.clear()
        self._drag_layers.clear()
        self._bake_mode.clear()

    def _get_or_bake_drag_layers(
        self,
        widget: QWidget,
        rw: int,
        rh: int,
        dpr: float,
        shell_rect: QRectF,
        radius: float,
    ) -> Tuple[QImage, QImage, QPainterPath]:
        wid = id(widget)
        cached = self._drag_layers.get(wid)
        if cached is not None and cached[3] == rw and cached[4] == rh and abs(cached[5] - dpr) < 1e-3:
            return cached[0], cached[1], cached[2]

        clip_path = QPainterPath()
        clip_path.addRoundedRect(shell_rect, radius, radius)

        shadow_img = QImage(rw, rh, QImage.Format_ARGB32_Premultiplied)
        shadow_img.setDevicePixelRatio(dpr)
        shadow_img.fill(Qt.transparent)

        fg_img = QImage(rw, rh, QImage.Format_ARGB32_Premultiplied)
        fg_img.setDevicePixelRatio(dpr)
        fg_img.fill(Qt.transparent)

        try:
            self._bake_mode[wid] = "shadow"
            widget.render(shadow_img, QPoint(0, 0), QRegion(), QWidget.RenderFlag.DrawWindowBackground)
            self._bake_mode[wid] = "overlay"
            widget.render(
                fg_img,
                QPoint(0, 0),
                QRegion(),
                QWidget.RenderFlag.DrawWindowBackground | QWidget.RenderFlag.DrawChildren,
            )
        finally:
            self._bake_mode.pop(wid, None)

        self._drag_layers[wid] = (shadow_img, fg_img, clip_path, rw, rh, dpr)
        return shadow_img, fg_img, clip_path

    def begin_drag(self) -> None:
        """拖动开始时拍一次整屏模糊快照并放大至 1:1 物理分辨率，拖动过程中零 BitBlt。"""
        if not self._enabled:
            return
        self._dragging = True
        vx, vy, vw, vh = _virtual_screen_rect()
        if vw <= 4 or vh <= 4:
            return
        buf = capture_screen_bgra(vx, vy, vw, vh)
        if not buf or _is_zero_frame(buf) or len(buf) < vw * vh * 4:
            return
        raw = QImage(buf, vw, vh, vw * 4, QImage.Format_RGB32)
        blurred = _pyramid_blur_image(raw, vw, vh)
        lum_img = blurred.scaled(128, 80, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        full_blur = blurred.scaled(vw, vh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        padded = _pad_small(full_blur, DRAG_PAD_PX)
        self._smooth_drag_lum.clear()
        self._drag_snapshot = (padded, lum_img, vx, vy, vw, vh, DRAG_PAD_PX)

    def end_drag(self) -> None:
        """结束拖动：释放 DIB 离屏表面，保留快照直至下一帧实时画面到达避免闪黑。"""
        self._dragging = False
        self._release_drag_surfaces()
        self._smooth_drag_lum.clear()
        self._last_union_sig = None
        self.request_refresh()

    def atomic_render_and_move(
        self,
        widget: QWidget,
        phys_x: int,
        phys_y: int,
        shell_rect: Optional[QRectF] = None,
        radius: float = 0.0,
    ) -> bool:
        """把新坐标对应的整窗画面离屏绘制，再单次 UpdateLayeredWindow 原子提交位置+像素。

        传入 shell_rect 时，阴影与前景（玻璃高光/边框 + 全部文字图标）只在拖动首帧烘焙一次，
        后续每帧只做 3 次纯位图合成，可将展开态拖动帧耗时压到 ~1 ms。
        """
        if not (self._enabled and self._dragging):
            return False
        try:
            hwnd = int(widget.winId())
            if not hwnd:
                return False
            dpr = float(widget.devicePixelRatioF()) or 1.0
            rect = get_window_phys_rect(hwnd)
            if rect is not None:
                rw, rh = rect[2], rect[3]
            else:
                rw = max(1, int(round(widget.width() * dpr)))
                rh = max(1, int(round(widget.height() * dpr)))
            wid = id(widget)
            surf = self._drag_surfaces.get(wid)
            if surf is None or not surf.matches(rw, rh, dpr):
                if surf is not None:
                    surf.release()
                surf = LayeredDragSurface(rw, rh, dpr)
                if not surf.valid:
                    return False
                self._drag_surfaces[wid] = surf

            if shell_rect is not None and self._drag_snapshot is not None:
                shadow_img, fg_img, clip_path = self._get_or_bake_drag_layers(
                    widget, rw, rh, dpr, shell_rect, radius
                )
                self._paint_override[wid] = (int(phys_x), int(phys_y), rw, rh)
                try:
                    surf.qimg.fill(Qt.transparent)
                    p = QPainter(surf.qimg)
                    p.setRenderHint(QPainter.Antialiasing, True)
                    p.drawImage(0, 0, shadow_img)
                    avg_lum = self.paint_for_widget(p, widget, clip_path)
                    if avg_lum is None:
                        p.fillPath(clip_path, QColor(20, 22, 32, 200))
                    else:
                        p.fillPath(clip_path, QColor(14, 14, 24, clear_glass_scrim_alpha(avg_lum)))
                    p.drawImage(0, 0, fg_img)
                    p.end()
                finally:
                    self._paint_override.pop(wid, None)
            else:
                self._paint_override[wid] = (int(phys_x), int(phys_y), rw, rh)
                try:
                    surf.qimg.fill(Qt.transparent)
                    flags = QWidget.RenderFlag.DrawWindowBackground | QWidget.RenderFlag.DrawChildren
                    widget.render(surf.qimg, QPoint(0, 0), QRegion(), flags)
                finally:
                    self._paint_override.pop(wid, None)
            return surf.commit(hwnd, phys_x, phys_y, opacity=float(widget.windowOpacity()))
        except Exception:
            return False

    def invalidate_cache(self) -> None:
        """清空帧与窗口句柄缓存（例如睡眠唤醒重建原生 HWND 后调用）。"""
        self._release_drag_surfaces()
        self._frames.clear()
        self._affinity.clear()
        self._drag_snapshot = None
        self._smooth_drag_lum.clear()
        self._last_capture_at = 0.0
        with self._lock:
            self._last_union_sig = None

    def register(self, widget: QWidget) -> None:
        wid = id(widget)
        self._widgets[wid] = weakref.ref(widget)
        self.sync_widget_state(widget)

    def unregister(self, widget: QWidget) -> None:
        wid = id(widget)
        self._widgets.pop(wid, None)
        self._frames.pop(wid, None)
        self._affinity.pop(wid, None)
        self._smooth_drag_lum.pop(wid, None)
        with self._lock:
            self._targets.pop(wid, None)
            self._last_union_sig = None
        set_exclude_from_capture(widget, False)

    def sync_widget_state(self, widget: QWidget) -> None:
        wid = id(widget)
        if wid not in self._widgets:
            return
        try:
            hwnd = int(widget.winId())
            vis = bool(self._enabled and widget.isVisible())
        except RuntimeError:
            return
        want = (hwnd, self._enabled)
        if self._affinity.get(wid) != want:
            ok = set_exclude_from_capture(widget, self._enabled)
            if ok and self._enabled:
                self._affinity[wid] = want
            else:
                self._affinity.pop(wid, None)
        with self._lock:
            self._targets[wid] = (hwnd, vis)

    def set_enabled(self, enabled: bool) -> None:
        changed = self._enabled != enabled
        self._enabled = enabled
        for wid, wref in list(self._widgets.items()):
            w = wref()
            if w is None:
                self._widgets.pop(wid, None)
                continue
            self.sync_widget_state(w)
            if changed:
                w.update()
        if not enabled:
            self._dragging = False
            self._release_drag_surfaces()
            self._drag_snapshot = None
            self._smooth_drag_lum.clear()
            self._frames.clear()
            self._last_capture_at = 0.0
            self._last_fg_sig = None
            with self._lock:
                self._last_union_sig = None
            return
        if self._thread is None or not self._thread.is_alive():
            self._stopped = False
            self._urgent = not self._dragging
            self._thread = threading.Thread(target=self._worker_loop, daemon=True)
            self._thread.start()
        elif not self._dragging:
            self.request_refresh()

    def request_refresh(self) -> None:
        if not self._enabled:
            return
        for wref in list(self._widgets.values()):
            w = wref()
            if w is not None:
                try:
                    hwnd = int(w.winId())
                    vis = bool(w.isVisible())
                    with self._lock:
                        self._targets[id(w)] = (hwnd, vis)
                except RuntimeError:
                    pass
        self._urgent = True
        self._wake.set()

    def shutdown(self) -> None:
        self._stopped = True
        self._enabled = False
        self._wake.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.4)
        self._thread = None
        for wref in list(self._widgets.values()):
            w = wref()
            if w is not None:
                set_exclude_from_capture(w, False)
        self._dragging = False
        self._release_drag_surfaces()
        self._drag_snapshot = None
        self._smooth_drag_lum.clear()
        self._frames.clear()
        self._affinity.clear()
        self._last_capture_at = 0.0
        self._last_fg_sig = None
        with self._lock:
            self._targets.clear()
            self._last_union_sig = None

    def inject_frame_for_test(self, widget: QWidget, pm: QPixmap, lum: float) -> None:
        self._frames[id(widget)] = (pm, lum)

    def paint_for_widget(
        self,
        painter: QPainter,
        widget: QWidget,
        clip_path: QPainterPath,
    ) -> Optional[float]:
        if self._drag_snapshot is not None:
            drag_img, lum_img, vx, vy, vw, vh, pad_px = self._drag_snapshot
            if not drag_img.isNull() and vw > 0 and vh > 0:
                wid = id(widget)
                rect = self._paint_override.get(wid)
                if rect is None:
                    try:
                        rect = get_window_phys_rect(int(widget.winId()))
                    except RuntimeError:
                        rect = None
                if rect is None:
                    rect = (widget.x(), widget.y(), widget.width(), widget.height())
                rx, ry, rw, rh = rect
                inner_w = max(1, drag_img.width() - 2 * pad_px)
                inner_h = max(1, drag_img.height() - 2 * pad_px)
                sx_ratio = inner_w / vw
                sy_ratio = inner_h / vh
                src = QRectF(
                    pad_px + (rx - vx) * sx_ratio,
                    pad_px + (ry - vy) * sy_ratio,
                    max(1.0, rw * sx_ratio),
                    max(1.0, rh * sy_ratio),
                )
                painter.save()
                painter.setClipPath(clip_path)
                painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
                dpr = float(widget.devicePixelRatioF()) or 1.0
                dst = QRectF(0.0, 0.0, rw / dpr, rh / dpr)
                painter.drawImage(dst, drag_img, src)
                painter.restore()
                lum = _local_luminance(lum_img, rx, ry, rw, rh, vx, vy, vw, vh)
                prev = self._smooth_drag_lum.get(wid)
                lum = lum if prev is None else (prev * 0.72 + lum * 0.28)
                self._smooth_drag_lum[wid] = lum
                return lum

        entry = self._frames.get(id(widget))
        if entry is None:
            return None
        pm, lum = entry
        if pm.isNull():
            return None
        painter.save()
        painter.setClipPath(clip_path)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.drawPixmap(
            QRectF(0.0, 0.0, float(widget.width()), float(widget.height())),
            pm,
            QRectF(0.0, 0.0, float(pm.width()), float(pm.height())),
        )
        painter.restore()
        return lum

    def _on_frame_captured(self, batch: list) -> None:
        if not self._enabled:
            return
        if not self._dragging:
            self._drag_snapshot = None
        for wid, img, lum in batch:
            wref = self._widgets.get(wid)
            w = wref() if wref is not None else None
            if w is None or img.isNull():
                continue
            self._frames[wid] = (QPixmap.fromImage(img), lum)
            w.update()

    def _worker_loop(self) -> None:
        while not self._stopped:
            if not self._enabled:
                self._wake.wait(0.4)
                self._wake.clear()
                continue
            if self._dragging:
                self._wake.wait(0.1)
                self._wake.clear()
                continue

            urgent = self._urgent
            self._urgent = False
            with self._lock:
                items = [(wid, hwnd) for wid, (hwnd, vis) in self._targets.items() if vis and hwnd]

            rects: List[Tuple[int, int, Tuple[int, int, int, int]]] = []
            for wid, hwnd in items:
                r = get_window_phys_rect(hwnd)
                if r is not None:
                    rects.append((wid, hwnd, r))

            if not rects:
                self._wake.wait(0.25)
                self._wake.clear()
                continue

            now = time.monotonic()
            fg_sig = _foreground_sig()
            fg_changed = fg_sig != self._last_fg_sig
            poll_interval = IDLE_POLL_EXPANDED_SEC if len(rects) > 1 else IDLE_POLL_COLLAPSED_SEC
            due = (
                urgent
                or self._last_capture_at == 0.0
                or fg_changed
                or (now - self._last_capture_at) >= poll_interval
            )
            if not due:
                self._wake.wait(0.25)
                self._wake.clear()
                continue

            try:
                vx, vy, vw, vh = _virtual_screen_rect()
                ux = max(vx, min(r[0] for _, _, r in rects) - BLEED_PHYS)
                uy = max(vy, min(r[1] for _, _, r in rects) - BLEED_PHYS)
                ux2 = min(vx + vw, max(r[0] + r[2] for _, _, r in rects) + BLEED_PHYS)
                uy2 = min(vy + vh, max(r[1] + r[3] for _, _, r in rects) + BLEED_PHYS)
                uw, uh = ux2 - ux, uy2 - uy
                if uw > 4 and uh > 4:
                    buf = capture_screen_bgra(ux, uy, uw, uh)
                    self._last_capture_at = now
                    self._last_fg_sig = fg_sig
                    if buf and not _is_zero_frame(buf):
                        rect_key = tuple((wid, r) for wid, _, r in rects)
                        union_sig = (ux, uy, uw, uh, rect_key, buf)
                        with self._lock:
                            unchanged = self._last_union_sig == union_sig
                            if not unchanged:
                                self._last_union_sig = union_sig
                        if not unchanged:
                            batch: List[Tuple[int, QImage, float]] = []
                            for wid, _, (rx, ry, rw, rh) in rects:
                                if self._stopped or not self._enabled or self._dragging:
                                    break
                                res = fast_blur_bgra_image(buf, uw, uh, rx - ux, ry - uy, rw, rh)
                                if res is not None:
                                    batch.append((wid, res[0], res[1]))
                            if batch and not self._dragging:
                                self.frame_captured.emit(batch)
            except Exception:
                pass

            self._wake.wait(0.25)
            self._wake.clear()


SHARED_LIVE_BACKDROP = LiveBackdropManager()
