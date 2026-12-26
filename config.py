"""集中配置：路径、轮询、UI 常量。"""
from __future__ import annotations

from pathlib import Path

# —— 数据与 Codex ——
DATA_DIR = Path.home() / ".codex-quota-widget"
HISTORY_FILE = DATA_DIR / "history.jsonl"
SETTINGS_FILE = DATA_DIR / "settings.json"
RUN_LOG = DATA_DIR / "run.log"

CODEX_DIR = Path.home() / ".codex"
AUTH_JSON = CODEX_DIR / "auth.json"
USAGE_API = "https://chatgpt.com/backend-api/wham/usage"
USAGE_PAGE = "https://chatgpt.com/codex/settings/usage"

ANTIGRAVITY_BRAIN_DIR = Path.home() / ".gemini" / "antigravity" / "brain"

POLL_INTERVAL_SEC = 60  # 额度轮询间隔（状态查询接口，不消耗额度；太密会被网关限流）
AGY_MAX_BACKOFF_SEC = 300  # agy 连续失败时的最大退避间隔（秒）
STALE_CYCLES = 3  # 连续失败达到 N 次后标记数据过期

# —— UI ——
DEFAULT_THEME = "dark_glass"
COLLAPSED_H = 34              # 折叠胶囊高度 px
PANEL_W, PANEL_H = 320, 340   # 展开面板尺寸 px
EXPAND_MS = 150               # 展开/收起动画时长

COLOR_GREEN = "#34d399"
COLOR_AMBER = "#fbbf24"
COLOR_RED = "#f87171"
