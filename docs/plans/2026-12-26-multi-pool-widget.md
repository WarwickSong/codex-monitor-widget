# Multi-Pool Quota Widget Implementation Plan

> **For agentic workers:** Implemented task-by-task with strict TDD on branch `dev` (pure Codex version frozen at `v0.1.0` / `release/v0.1`).

**Goal:** Extend `codex-quota-widget` to display Codex, Gemini, and Claude Opus quota pools side-by-side with three switchable themes (深色玻璃 / 透明玻璃 / 精密仪器), hover-only pin button, expandable per-pool details, and Antigravity token/throughput telemetry.

**Architecture:** Independent `agy.py` and `agy_tokens.py` data collectors feed a pure-Python `viewmodel.py` (`QuotaStore`, focus/status rules, stale detection, exponential backoff). `history.py` partitions snapshots by `pool` while treating legacy rows as `codex`. A `themes/` package implements `DarkGlassTheme`, `ClearGlassTheme` (pre-baked padded wallpaper Gaussian blur), and `InstrumentTheme`, consumed by a custom-painted `QuotaWidget` and `PanelPopup`.

**Tech Stack:** Python 3.10+, PySide6 6.12.0, requests 2.34.2, unittest.

**Spec:** [2026-12-26-multi-pool-widget-design.md](../2026-12-26-multi-pool-widget-design.md)

## Global Constraints
- Zero extra pip dependencies beyond `requirements.txt` (`PySide6`, `requests`).
- Keep all commits on `dev`; do not modify `master`, `release/v0.1`, or `archive/pre-quota-widget-2026-11-07`.
- All unit tests isolate state inside `tempfile.TemporaryDirectory()` and disable `QSystemTrayIcon` in GUI tests.
- Every task follows RED → GREEN → full test suite → commit.

## Tasks
1. **Task 1**: Multi-pool `history.py` with legacy `codex` fallback and `load_raw_samples`.
2. **Task 2**: Shared `pretty_model_name` & Codex model capture in `tokens.py`, plus `agy_tokens.py` (transcript parsing, dominant-model `tok/s`, and 1% calibration aligned with `history.load_raw_samples`).
3. **Task 3**: `viewmodel.py` (`PoolTelemetry`, `PoolView`, `WidgetViewModel`, `QuotaStore`, status/focus/advice rules, error normalization, stale tracking, and `agy` backoff).
4. **Task 4**: `themes/` (`base.py`, `icons.py`, `wallpaper.py`, `glass.py`, `instrument.py`, `__init__.py`) and offscreen rendering + blur tests.
5. **Task 5**: Rebuild `widget.py` and `main.py` for multi-pool display, hover pin, expandable row details, right-click & tray theme menus, and full UI tests.
