"""本地快照与设置存取：~/.codex-quota-widget/ 下 jsonl + json。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import List, Optional, Tuple

from config import DATA_DIR, HISTORY_FILE, SETTINGS_FILE


def append_sample(snapshot, pool: Optional[str] = None) -> None:
    """把一次成功拉取的周窗口快照写进 history.jsonl（失败安全，不抛）。

    同时支持 UsageSnapshot 与 PoolSnapshot；未指定 pool 时取 snapshot.pool_id，
    缺省归入 "codex"。
    """
    if getattr(snapshot, "weekly", None) is None:
        return
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        pool_id = pool or getattr(snapshot, "pool_id", None) or "codex"
        row = {
            "pool": pool_id,
            "ts": snapshot.fetched_at,
            "used": snapshot.weekly.used_pct,
            "resets_at": snapshot.weekly.resets_at,
            "win_min": snapshot.weekly.window_minutes,
        }
        with HISTORY_FILE.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass  # 写入失败只降级预估精度，不影响 UI


def load_samples(days: float = 14.0, pool: str = "codex") -> List[Tuple[datetime, float]]:
    """读最近 N 天指定池子的 (本地时间, used%) 样本，升序；缺 pool 字段视为 codex。"""
    if not HISTORY_FILE.exists():
        return []
    cutoff = datetime.now() - timedelta(days=days)
    out: List[Tuple[datetime, float]] = []
    for line in HISTORY_FILE.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
            if (row.get("pool") or "codex") != pool:
                continue
            ts = datetime.fromtimestamp(row["ts"])
            if ts >= cutoff:
                out.append((ts, float(row["used"])))
        except (ValueError, KeyError, TypeError, OSError):
            continue
    out.sort()
    return out


def load_raw_samples(days: float = 30.0, pool: str = "codex") -> List[Tuple[float, float, int]]:
    """读最近 N 天指定池子的 (epoch 秒, used%, resets_at) 原始样本，升序；用于 1% 校准。"""
    if not HISTORY_FILE.exists():
        return []
    cutoff = (datetime.now() - timedelta(days=days)).timestamp()
    out: List[Tuple[float, float, int]] = []
    for line in HISTORY_FILE.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
            if (row.get("pool") or "codex") != pool:
                continue
            resets = row.get("resets_at")
            if resets is None:
                continue
            ts = float(row["ts"])
            if ts >= cutoff:
                out.append((ts, float(row["used"]), int(resets)))
        except (ValueError, KeyError, TypeError, OSError):
            continue
    out.sort()
    return out


def save_settings(data: dict) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass  # 记不住位置就用默认位置


def load_settings() -> dict:
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
