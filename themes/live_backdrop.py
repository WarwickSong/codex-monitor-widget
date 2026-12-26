"""透明玻璃实时背后窗口穿透模糊：WDA_EXCLUDEFROMCAPTURE + 后台 BitBlt + 降采样高斯模糊。

工作原理：
1. 启用「透明玻璃」时，对小窗与展开面板调用 SetWindowDisplayAffinity(..., WDA_EXCLUDEFROMCAPTURE)，
   使系统屏幕捕获跳过悬浮窗自身（副作用：启用透明玻璃期间，系统截图里拍不到悬浮窗；切换回深色玻璃或
   精密仪器时立即恢复 WDA_NONE）。
2. 后台守护线程使用 Win32 GetWindowRect + BitBlt 捕获悬浮窗正后方的真实桌面与软件窗口像素；
   若画面与上一帧完全一致则不发信号（静止时 GUI 线程零重绘、零模糊开销）。
3. GUI 线程对降采样后的画面做边缘填充高斯模糊，在 paint_shell 中按 28px/17px 圆角路径精确裁切绘制。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading
import weakref
from typing import Dict, Optional, Tuple

from PySide6.QtCore import QObject, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QGraphicsBlurEffect, QGraphicsPixmapItem, QGraphicsScene, QWidget

WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011
SRCCOPY = 0x00CC0020

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

DOWNSCALE = 4
BLEED_PHYS = 24
BLUR_RADIUS = 10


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


_BLUR_SCENE: Optional[QGraphicsScene] = None
_BLUR_ITEM: Optional[QGraphicsPixmapItem] = None


def _get_blur_rig() -> Tuple[QGraphicsScene, QGraphicsPixmapItem]:
    global _BLUR_SCENE, _BLUR_ITEM
    if _BLUR_SCENE is None or _BLUR_ITEM is None:
        _BLUR_SCENE = QGraphicsScene()
        _BLUR_ITEM = QGraphicsPixmapItem()
        eff = QGraphicsBlurEffect()
        eff.setBlurRadius(BLUR_RADIUS)
        _BLUR_ITEM.setGraphicsEffect(eff)
        _BLUR_SCENE.addItem(_BLUR_ITEM)
    return _BLUR_SCENE, _BLUR_ITEM


def blur_bgra_frame(
    buf: bytes,
    cw: int,
    ch: int,
    pad_x: int,
    pad_y: int,
    rw: int,
    rh: int,
) -> Optional[Tuple[QPixmap, float]]:
    """必须在 GUI 线程调用：将捕获到的 BGRA 字节降采样模糊并裁回窗口区域。"""
    if not buf or cw <= 2 or ch <= 2 or rw <= 2 or rh <= 2 or len(buf) < cw * ch * 4:
        return None
    raw = QImage(buf, cw, ch, cw * 4, QImage.Format_RGB32)
    sw = max(4, int(round(cw / DOWNSCALE)))
    sh = max(4, int(round(ch / DOWNSCALE)))
    small = raw.scaled(sw, sh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    lum = _avg_luminance(small)

    epad = 14
    padded = _pad_small(small, epad)
    scene, item = _get_blur_rig()
    scene.setSceneRect(0, 0, padded.width(), padded.height())
    item.setPixmap(QPixmap.fromImage(padded))

    sx = epad + pad_x * (sw / cw)
    sy = epad + pad_y * (sh / ch)
    tw = max(4, int(round(rw * (sw / cw))))
    th = max(4, int(round(rh * (sh / ch))))

    out = QImage(tw, th, QImage.Format_ARGB32_Premultiplied)
    out.fill(QColor("#14151c"))
    p = QPainter(out)
    scene.render(p, QRectF(0, 0, tw, th), QRectF(sx, sy, rw * (sw / cw), rh * (sh / ch)))
    p.end()
    return QPixmap.fromImage(out), lum


class LiveBackdropManager(QObject):
    """管理透明玻璃主题下的窗口捕获排除与后台实时背景模糊刷新。"""

    frame_captured = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self._widgets: Dict[int, weakref.ReferenceType[QWidget]] = {}
        self._targets: Dict[int, Tuple[int, bool]] = {}  # wid -> (hwnd, should_capture)
        self._affinity: Dict[int, Tuple[int, bool]] = {}  # wid -> (hwnd, excluded)
        self._lock = threading.Lock()
        self._frames: Dict[int, Tuple[QPixmap, float]] = {}
        self._last_raw: Dict[int, Tuple[int, int, int, int, bytes]] = {}
        self._enabled = False
        self._urgent = False
        self._stopped = False
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.frame_captured.connect(self._on_frame_captured)

    def register(self, widget: QWidget) -> None:
        wid = id(widget)
        self._widgets[wid] = weakref.ref(widget)
        self.sync_widget_state(widget)

    def unregister(self, widget: QWidget) -> None:
        wid = id(widget)
        self._widgets.pop(wid, None)
        self._frames.pop(wid, None)
        self._affinity.pop(wid, None)
        with self._lock:
            self._targets.pop(wid, None)
            self._last_raw.pop(wid, None)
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
            self._frames.clear()
            with self._lock:
                self._last_raw.clear()
            return
        if self._thread is None or not self._thread.is_alive():
            self._stopped = False
            self._thread = threading.Thread(target=self._worker_loop, daemon=True)
            self._thread.start()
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
        self._frames.clear()
        self._affinity.clear()
        with self._lock:
            self._targets.clear()
            self._last_raw.clear()

    def inject_frame_for_test(self, widget: QWidget, pm: QPixmap, lum: float) -> None:
        self._frames[id(widget)] = (pm, lum)

    def paint_for_widget(
        self,
        painter: QPainter,
        widget: QWidget,
        clip_path: QPainterPath,
    ) -> Optional[float]:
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

    def _on_frame_captured(self, payload: tuple) -> None:
        wid, buf, cw, ch, pad_x, pad_y, rw, rh = payload
        if not self._enabled:
            return
        wref = self._widgets.get(wid)
        w = wref() if wref is not None else None
        if w is None:
            return
        res = blur_bgra_frame(buf, cw, ch, pad_x, pad_y, rw, rh)
        if res is None:
            return
        self._frames[wid] = res
        w.update()

    def _worker_loop(self) -> None:
        while not self._stopped:
            if not self._enabled:
                self._wake.wait(0.4)
                self._wake.clear()
                continue
            self._urgent = False
            with self._lock:
                items = [(wid, hwnd) for wid, (hwnd, vis) in self._targets.items() if vis and hwnd]
            if items:
                vx, vy, vw, vh = _virtual_screen_rect()
                for wid, hwnd in items:
                    if self._stopped or not self._enabled:
                        break
                    try:
                        rect = get_window_phys_rect(hwnd)
                        if rect is None:
                            continue
                        rx, ry, rw, rh = rect
                        cx = max(vx, rx - BLEED_PHYS)
                        cy = max(vy, ry - BLEED_PHYS)
                        cx2 = min(vx + vw, rx + rw + BLEED_PHYS)
                        cy2 = min(vy + vh, ry + rh + BLEED_PHYS)
                        cw, ch = cx2 - cx, cy2 - cy
                        if cw <= 4 or ch <= 4:
                            continue
                        buf = capture_screen_bgra(cx, cy, cw, ch)
                        if not buf:
                            continue
                        # 全零画面（锁屏或安全桌面）跳过，保留上一有效帧或回退
                        if buf[:64] == b"\x00" * 64 and not any(buf[::4096]):
                            continue
                        sig = (rx, ry, rw, rh, buf)
                        with self._lock:
                            if self._last_raw.get(wid) == sig:
                                continue
                            self._last_raw[wid] = sig
                        self.frame_captured.emit((wid, buf, cw, ch, rx - cx, ry - cy, rw, rh))
                    except Exception:
                        continue
            wait_sec = 0.025 if self._urgent else 0.095
            self._wake.wait(wait_sec)
            self._wake.clear()


SHARED_LIVE_BACKDROP = LiveBackdropManager()
