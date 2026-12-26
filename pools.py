"""额度池快照：Codex 与 Antigravity 各分组共用的数据结构。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from usage import RateWindow


@dataclass(frozen=True)
class PoolSnapshot:
    pool_id: str                      # "codex" | "gemini" | "claude" | 其他未知分组
    label: str
    fetched_at: float
    weekly: Optional[RateWindow] = None
    five_hour: Optional[RateWindow] = None
    error: Optional[str] = None
