"""主题注册表。"""
from __future__ import annotations

from typing import Dict

from config import DEFAULT_THEME
from themes.base import Theme, pool_color
from themes.glass import ClearGlassTheme, DarkGlassTheme
from themes.instrument import InstrumentTheme

THEME_ORDER = ("clear_glass", "dark_glass", "instrument")

_THEMES: Dict[str, Theme] = {
    "clear_glass": ClearGlassTheme(),
    "dark_glass": DarkGlassTheme(),
    "instrument": InstrumentTheme(),
}

THEME_LABELS = {tid: _THEMES[tid].label for tid in THEME_ORDER}


def get_theme(theme_id: str | None) -> Theme:
    if theme_id in _THEMES:
        return _THEMES[theme_id]
    return _THEMES[DEFAULT_THEME]


__all__ = ["THEME_LABELS", "THEME_ORDER", "Theme", "get_theme", "pool_color"]
