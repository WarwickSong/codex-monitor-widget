"""Antigravity 额度：调用 `agy usage --json` 并解析（解析为纯函数）。

返回结构见 docs/2026-12-26-multi-pool-widget-design.md 第 2.2 节。
`agy usage` 只查状态、不发起模型调用，不消耗额度。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Optional

from pools import PoolSnapshot
from usage import RateWindow

WINDOW_MINUTES = {"weekly": 7 * 24 * 60, "5h": 5 * 60}
# bucket.id 前缀 → (池子 id, 显示名)
KNOWN_GROUPS = {"gemini": ("gemini", "Gemini"), "3p": ("claude", "Claude Opus")}
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class AgyError(RuntimeError):
    """agy 未安装、未登录、超时或返回无法解析。"""


def _epoch(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())


def _bucket_window(bucket: dict) -> Optional[RateWindow]:
    minutes = WINDOW_MINUTES.get(bucket.get("window"))
    frac = bucket.get("remaining_fraction")
    reset = bucket.get("reset_time")
    if minutes is None or frac is None:
        return None
    try:
        resets_at = _epoch(reset) if reset else None
        return RateWindow(used_pct=(1.0 - float(frac)) * 100.0,
                          window_minutes=minutes, resets_at=resets_at)
    except (TypeError, ValueError):
        return None


def _group_identity(group: dict) -> tuple:
    for bucket in group.get("buckets") or []:
        prefix = str(bucket.get("id", "")).split("-", 1)[0]
        if prefix:
            return KNOWN_GROUPS.get(prefix, (prefix, group.get("name") or prefix))
    name = group.get("name") or "unknown"
    return name.lower().split()[0], name


def parse_agy_usage(payload: dict, fetched_at: Optional[float] = None) -> Dict[str, PoolSnapshot]:
    """`agy usage --json` 的结果 → {池子 id: PoolSnapshot}。"""
    if payload.get("status") != "SUCCESS":
        raise AgyError(str(payload.get("response") or payload.get("status") or "agy 返回失败"))
    now = time.time() if fetched_at is None else fetched_at
    groups = ((payload.get("command") or {}).get("data") or {}).get("groups") or []
    pools: Dict[str, PoolSnapshot] = {}
    for group in groups:
        pool_id, label = _group_identity(group)
        weekly = five = None
        for bucket in group.get("buckets") or []:
            win = _bucket_window(bucket)
            if win is None:
                continue
            if bucket.get("window") == "weekly" and weekly is None:
                weekly = win
            elif bucket.get("window") == "5h" and five is None:
                five = win
        pools[pool_id] = PoolSnapshot(pool_id=pool_id, label=label, fetched_at=now,
                                      weekly=weekly, five_hour=five)
    return pools


def find_agy(which: Callable[[str], Optional[str]] = shutil.which,
             localappdata: Optional[str] = os.environ.get("LOCALAPPDATA")) -> Optional[str]:
    """先找 PATH，再找官方安装脚本的默认位置 %LOCALAPPDATA%\\agy\\bin\\agy.exe。"""
    found = which("agy")
    if found:
        return found
    if localappdata:
        exe = Path(localappdata) / "agy" / "bin" / "agy.exe"
        if exe.is_file():
            return str(exe)
    return None


def fetch_agy(exe: Optional[str] = None, timeout: float = 20.0,
              runner: Callable = subprocess.run) -> Dict[str, PoolSnapshot]:
    """运行 `agy usage --json` 并解析；任何失败都抛 AgyError，由调用方转成过期状态。"""
    if not exe:
        raise AgyError("未安装 agy（Antigravity CLI）")
    try:
        proc = runner([exe, "usage", "--json"], capture_output=True, text=True,
                      encoding="utf-8", errors="replace", timeout=timeout,
                      creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise AgyError(f"agy usage 超时（{timeout:.0f} 秒）") from None
    except OSError as exc:
        raise AgyError(f"无法运行 agy：{exc}") from None
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise AgyError(msg[0] if msg else f"agy usage 退出码 {proc.returncode}")
    try:
        payload = json.loads(proc.stdout.lstrip("\ufeff"))
    except ValueError:
        raise AgyError("agy usage 返回的不是 JSON") from None
    return parse_agy_usage(payload)
