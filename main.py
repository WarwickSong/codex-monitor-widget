"""入口：单实例守卫、运行日志、多额度池悬浮窗与后台轮询线程。"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
import traceback
from datetime import datetime

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from agy import AgyError, fetch_agy, find_agy
from agy_tokens import (
    agy_calibration,
    agy_inference_stats,
    agy_window_usage,
    refresh_agy_tokens,
)
from config import POLL_INTERVAL_SEC, RUN_LOG
from history import load_raw_samples
from tokens import (
    cache_hit_rate,
    inference_stats,
    marginal_series,
    marginal_token_stats,
    refresh as refresh_tokens,
    window_usage,
)
from usage import CodexAuthError, UsageSnapshot, fetch_usage
from viewmodel import PoolTelemetry
from widget import QuotaWidget

_MUTEX = None  # 持有引用，进程存活期间互斥体不释放


def _acquire_single_instance() -> bool:
    """同名互斥体已存在说明已有实例，直接退出（静默）。"""
    global _MUTEX
    _MUTEX = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\CodexQuotaWidget")
    return ctypes.windll.kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def _log_run(msg: str) -> None:
    try:
        with open(RUN_LOG, "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%m-%d %H:%M:%S} pid={os.getpid()} {msg}\n")
    except OSError:
        pass


def _collect_codex_tokens(widget: QuotaWidget, snap: UsageSnapshot) -> None:
    try:
        sessions = refresh_tokens()
        weekly = snap.weekly
        if weekly and weekly.resets_at:
            window_start = weekly.resets_at - weekly.window_minutes * 60
        else:
            window_start = time.time() - 7 * 86400
        in_t, cached, out = window_usage(sessions, window_start)
        speed = inference_stats(sessions, window_min=60.0)
        marginal = marginal_token_stats(sessions)
        widget.submit_telemetry("codex", PoolTelemetry(
            in_t=in_t,
            cached_t=cached,
            out_t=out,
            hit_rate=cache_hit_rate(in_t, cached),
            per_pct_last=marginal["last"] if marginal else None,
            per_pct_med=marginal["median"] if marginal else None,
            eq_series=marginal_series(sessions, limit=100),
            speed=speed.get("rate"),
            speed_convs=speed.get("convs", 0),
            model_name=speed.get("model"),
        ))
    except Exception as exc:
        if os.environ.get("CQ_DEBUG"):
            print(f"[CQ] codex tokens error: {exc}", flush=True)


def _collect_agy_tokens(widget: QuotaWidget, pools: dict) -> None:
    try:
        transcripts = refresh_agy_tokens()
        for pid in ("gemini", "claude"):
            psnap = pools.get(pid)
            if psnap and psnap.weekly and psnap.weekly.resets_at:
                window_start = psnap.weekly.resets_at - psnap.weekly.window_minutes * 60
            else:
                window_start = time.time() - 7 * 86400
            in_t, cached, out = agy_window_usage(transcripts, pid, window_start)
            speed = agy_inference_stats(transcripts, pid, window_min=60.0)
            raw_hist = load_raw_samples(days=30.0, pool=pid)
            cal = agy_calibration(transcripts, pid, raw_hist)
            widget.submit_telemetry(pid, PoolTelemetry(
                in_t=in_t,
                cached_t=cached,
                out_t=out,
                hit_rate=cache_hit_rate(in_t, cached),
                per_pct_last=cal["per_pct_last"],
                per_pct_med=cal["per_pct_med"],
                eq_series=cal["eq_series"],
                speed=speed.get("rate"),
                speed_convs=speed.get("convs", 0),
                model_name=speed.get("model"),
                calibrating_tokens=cal["calibrating_tokens"],
            ))
    except Exception as exc:
        if os.environ.get("CQ_DEBUG"):
            print(f"[CQ] agy tokens error: {exc}", flush=True)


def _fetch_once(widget: QuotaWidget, force: bool = False) -> None:
    # 1) Codex
    try:
        snap = fetch_usage()
    except CodexAuthError as exc:
        snap = UsageSnapshot(fetched_at=time.time(), error=str(exc))
    except Exception as exc:
        snap = UsageSnapshot(fetched_at=time.time(), error=str(exc))
    if os.environ.get("CQ_DEBUG"):
        print(f"[CQ] codex {snap}", flush=True)
    widget.submit_codex(snap)
    _collect_codex_tokens(widget, snap)

    # 2) Antigravity（遵循失败退避，手动刷新传 force=True）
    now = time.time()
    if not widget.store.should_poll_agy(now=now, force=force):
        return
    try:
        exe = find_agy()
        pools = fetch_agy(exe=exe)
    except AgyError as exc:
        if os.environ.get("CQ_DEBUG"):
            print(f"[CQ] agy error: {exc}", flush=True)
        widget.submit_agy_error(str(exc), time.time())
        _collect_agy_tokens(widget, {})
        return
    except Exception as exc:
        widget.submit_agy_error(str(exc), time.time())
        _collect_agy_tokens(widget, {})
        return
    if os.environ.get("CQ_DEBUG"):
        print(f"[CQ] agy {list(pools.keys())}", flush=True)
    widget.submit_agy(pools)
    _collect_agy_tokens(widget, pools)


def main() -> int:
    if not _acquire_single_instance():
        return 0
    app = QApplication(sys.argv)
    app.setApplicationName("Codex Quota Widget")
    font = QFont()
    font.setFamilies(["Segoe UI Variable Text", "Segoe UI",
                      "Microsoft YaHei UI", "Microsoft YaHei"])
    font.setPointSize(9)
    app.setFont(font)
    widget = QuotaWidget()
    app.aboutToQuit.connect(lambda: _log_run("quit"))
    _log_run("start")

    def refresh_now() -> None:
        threading.Thread(target=_fetch_once, args=(widget, True), daemon=True).start()

    widget.refresh_callback = refresh_now
    widget.show()
    refresh_now()

    stop = threading.Event()

    def poll_loop() -> None:
        while not stop.wait(POLL_INTERVAL_SEC):
            _fetch_once(widget, False)

    threading.Thread(target=poll_loop, daemon=True).start()
    rc = app.exec()
    stop.set()
    return rc


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        with open("crash.log", "a", encoding="utf-8") as fh:
            fh.write(traceback.format_exc() + "\n")
        raise
