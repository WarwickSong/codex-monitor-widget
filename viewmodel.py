"""多池视图模型与状态机：纯 Python，无 Qt 依赖。

负责合并 Codex 与 Antigravity 额度快照、调用 forecast.py 计算双口径续航、
判断状态与焦点池子、生成切换建议、管理过期标记与 agy 失败退避。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, List, Optional, Tuple

from config import AGY_MAX_BACKOFF_SEC, POLL_INTERVAL_SEC, STALE_CYCLES
from forecast import forecast
from pools import PoolSnapshot
from usage import UsageSnapshot

POOL_ORDER = ("codex", "gemini", "claude")
POOL_LABELS = {
    "codex": ("Codex", "Codex"),
    "gemini": ("Gemini", "Gemini"),
    "claude": ("Claude Opus", "Opus"),
}
SHARED_NOTES = {
    "claude": "与同组其他模型共用额度",
}


def normalize_error(source: str, raw_err: Optional[str]) -> str:
    """把各来源的底层报错整理成界面友好的简短中文提示。"""
    msg = (raw_err or "").strip()
    low = msg.lower()
    if "未安装" in msg:
        return "未安装 agy"
    if "api key" in low or "not available" in low:
        return "API Key 登录不支持额度查询"
    if any(k in low for k in ("login", "sign in", "signed in")) or any(
        k in msg for k in ("未登录", "令牌", "auth.json")
    ):
        return "未登录（请运行 agy login）" if source == "agy" else "未登录 Codex"
    if len(msg) > 64:
        return msg[:61] + "…"
    return msg or "读取失败"


def fmt_reset_5h(seconds: float) -> str:
    secs = max(0, int(round(seconds)))
    if secs < 60:
        return "即将"
    total_min = secs // 60
    h, m = divmod(total_min, 60)
    if h == 0:
        return f"{m} 分钟"
    if m == 0:
        return f"{h} 小时"
    return f"{h} 小时 {m} 分"


@dataclass
class PoolTelemetry:
    in_t: int = 0
    cached_t: int = 0
    out_t: int = 0
    hit_rate: Optional[float] = None
    per_pct_last: Optional[float] = None
    per_pct_med: Optional[float] = None
    eq_series: list = field(default_factory=list)
    speed: Optional[float] = None
    speed_convs: int = 0
    model_name: Optional[str] = None
    calibrating_tokens: int = 0


@dataclass(frozen=True)
class PoolView:
    pool_id: str
    label: str
    short_label: str
    status: str                           # "burst" | "fast" | "tight" | "ok" | "unavail"
    weekly_remain_pct: Optional[float]
    five_hour_remain_pct: Optional[float]
    reset_weekly_days: Optional[float]
    reset_5h_text: str
    time_cursor_pct: Optional[float]      # 匀速消耗时应剩 %（0..100）
    runway_days: Optional[float]          # 每天都用口径：还能撑几天
    wd_runway_days: Optional[float]       # 只在工作日用口径：还能撑几个工作日
    wd_remaining_days: Optional[float]    # 距重置还剩几个工作日
    remain_equiv_tokens: Optional[float]  # 剩余等价 token（优先中位）
    telemetry: PoolTelemetry
    shared_note: Optional[str]
    error: Optional[str]
    is_stale: bool
    window_start_ts: Optional[float] = None


@dataclass(frozen=True)
class WidgetViewModel:
    pools: List[PoolView]
    focus: Optional[PoolView]
    advice: Optional[str]
    is_stale: bool
    stale_minutes: Optional[int]
    stale_error: Optional[str]
    updated_time_text: str


@dataclass
class _SourceState:
    last_ok_at: Optional[float] = None
    fail_count: int = 0
    last_error: Optional[str] = None
    next_poll_at: float = 0.0

    def is_stale(self) -> bool:
        return self.last_ok_at is not None and self.fail_count >= STALE_CYCLES

    def stale_minutes(self, now: float) -> Optional[int]:
        if not self.is_stale() or self.last_ok_at is None:
            return None
        return max(1, int((now - self.last_ok_at) // 60))


class QuotaStore:
    """维护三个额度池的最新成功快照、遥测数据、错误退避与过期状态。"""

    def __init__(self) -> None:
        self._snapshots: Dict[str, PoolSnapshot] = {}
        self._telemetry: Dict[str, PoolTelemetry] = {}
        self._sources: Dict[str, _SourceState] = {
            "codex": _SourceState(),
            "agy": _SourceState(),
        }
        self._agy_ids: List[str] = ["gemini", "claude"]

    def record_codex_success(self, snap: UsageSnapshot, now: Optional[float] = None) -> None:
        ts = snap.fetched_at if now is None else now
        if snap.weekly is None:
            self.record_codex_error(snap.error or "Codex 未返回周额度", ts)
            return
        label, _ = POOL_LABELS["codex"]
        self._snapshots["codex"] = PoolSnapshot(
            pool_id="codex",
            label=label,
            fetched_at=snap.fetched_at,
            weekly=snap.weekly,
            five_hour=snap.five_hour,
            error=None,
        )
        st = self._sources["codex"]
        st.last_ok_at = ts
        st.fail_count = 0
        st.last_error = None
        st.next_poll_at = 0.0

    def record_codex_error(self, err: str, now: Optional[float] = None) -> None:
        ts = time.time() if now is None else now
        st = self._sources["codex"]
        st.fail_count += 1
        st.last_error = normalize_error("codex", err)
        st.next_poll_at = ts + POLL_INTERVAL_SEC

    def record_agy_success(self, pools: Dict[str, PoolSnapshot], now: Optional[float] = None) -> None:
        ts = time.time() if now is None else now
        if not pools:
            self.record_agy_error("agy usage 未返回额度分组", ts)
            return
        for pid, psnap in pools.items():
            if psnap.weekly is not None or psnap.five_hour is not None:
                self._snapshots[pid] = psnap
                if pid not in self._agy_ids:
                    self._agy_ids.append(pid)
        st = self._sources["agy"]
        st.last_ok_at = ts
        st.fail_count = 0
        st.last_error = None
        st.next_poll_at = 0.0

    def record_agy_error(self, err: str, now: Optional[float] = None) -> None:
        ts = time.time() if now is None else now
        st = self._sources["agy"]
        st.fail_count += 1
        st.last_error = normalize_error("agy", err)
        delay = min(AGY_MAX_BACKOFF_SEC, POLL_INTERVAL_SEC * (2 ** min(st.fail_count, 3)))
        st.next_poll_at = ts + delay

    def should_poll_agy(self, now: Optional[float] = None, force: bool = False) -> bool:
        if force:
            return True
        ts = time.time() if now is None else now
        return ts >= self._sources["agy"].next_poll_at

    def set_telemetry(self, pool_id: str, telemetry: PoolTelemetry) -> None:
        self._telemetry[pool_id] = telemetry

    def _source_of(self, pool_id: str) -> str:
        return "codex" if pool_id == "codex" else "agy"

    def _build_pool_view(
        self,
        pool_id: str,
        now_ts: float,
        history_loader: Callable[[str], List[Tuple[datetime, float]]],
    ) -> PoolView:
        src = self._sources[self._source_of(pool_id)]
        snap = self._snapshots.get(pool_id)
        default_label, default_short = POOL_LABELS.get(pool_id, (snap.label if snap else pool_id, pool_id))
        label = POOL_LABELS[pool_id][0] if pool_id in POOL_LABELS else default_label
        short_label = POOL_LABELS[pool_id][1] if pool_id in POOL_LABELS else default_short
        tel = self._telemetry.get(pool_id, PoolTelemetry())
        is_stale = src.is_stale()

        if snap is None or snap.weekly is None:
            return PoolView(
                pool_id=pool_id,
                label=label,
                short_label=short_label,
                status="unavail",
                weekly_remain_pct=None,
                five_hour_remain_pct=None,
                reset_weekly_days=None,
                reset_5h_text="",
                time_cursor_pct=None,
                runway_days=None,
                wd_runway_days=None,
                wd_remaining_days=None,
                remain_equiv_tokens=None,
                telemetry=tel,
                shared_note=SHARED_NOTES.get(pool_id),
                error=src.last_error or "加载中…",
                is_stale=False,
            )

        w = snap.weekly
        w_remain = max(0.0, min(100.0, 100.0 - w.used_pct))
        h_remain = None
        h_text = ""
        if snap.five_hour is not None:
            h_remain = max(0.0, min(100.0, 100.0 - snap.five_hour.used_pct))
            if snap.five_hour.resets_at:
                h_text = fmt_reset_5h(snap.five_hour.resets_at - now_ts)

        reset_days = None
        time_cursor = None
        runway_days = None
        wd_runway_days = None
        wd_remaining_days = None
        end_rem_pct = None
        window_start_ts = None
        if w.resets_at:
            rem_sec = max(0.0, w.resets_at - now_ts)
            reset_days = rem_sec / 86400.0
            win_sec = max(1.0, w.window_minutes * 60.0)
            window_start_ts = float(w.resets_at) - win_sec
            time_cursor = max(0.0, min(100.0, rem_sec / win_sec * 100.0))
            fc = forecast(
                w.used_pct,
                datetime.fromtimestamp(w.resets_at),
                w.window_minutes,
                now=datetime.fromtimestamp(now_ts),
                history_samples=history_loader(pool_id),
            )
            runway_days = fc.every_day.days_left
            wd_runway_days = fc.working_day.days_left
            wd_remaining_days = fc.remaining_wd_h / 24.0
            end_rem_pct = fc.every_day.end_remaining_pct

        if h_remain is not None and h_remain < 20.0:
            status = "burst"
        elif end_rem_pct is not None and end_rem_pct < 0.0:
            deficit = (reset_days - runway_days) if (reset_days is not None and runway_days is not None) else 0.0
            is_critical = (
                (runway_days is not None and runway_days <= 1.0)
                or w_remain < 15.0
                or (runway_days is not None and reset_days is not None and runway_days < reset_days * 0.5)
            )
            if is_critical:
                status = "fast"
            elif deficit >= 0.25 or runway_days is None:
                status = "tight"
            else:
                status = "ok"
        else:
            status = "ok"

        per_pct = tel.per_pct_med or tel.per_pct_last
        remain_equiv = per_pct * w_remain if per_pct else None

        return PoolView(
            pool_id=pool_id,
            label=label,
            short_label=short_label,
            status=status,
            weekly_remain_pct=w_remain,
            five_hour_remain_pct=h_remain,
            reset_weekly_days=reset_days,
            reset_5h_text=h_text,
            time_cursor_pct=time_cursor,
            runway_days=runway_days,
            wd_runway_days=wd_runway_days,
            wd_remaining_days=wd_remaining_days,
            remain_equiv_tokens=remain_equiv,
            telemetry=tel,
            shared_note=SHARED_NOTES.get(pool_id),
            error=src.last_error if src.fail_count > 0 else None,
            is_stale=is_stale,
            window_start_ts=window_start_ts,
        )

    def build_view_model(
        self,
        now: Optional[float] = None,
        history_loader: Optional[Callable[[str], List[Tuple[datetime, float]]]] = None,
    ) -> WidgetViewModel:
        now_ts = time.time() if now is None else now
        loader = history_loader or (lambda _pid: [])

        ids: List[str] = list(POOL_ORDER)
        for pid in self._agy_ids:
            if pid not in ids:
                ids.append(pid)

        pools = [self._build_pool_view(pid, now_ts, loader) for pid in ids]
        active = [p for p in pools if p.status != "unavail"]
        focus = _pick_focus(active)
        advice = _build_advice(active, focus) if focus is not None else None

        stale_sources = [s for s in self._sources.values() if s.is_stale()]
        is_stale = bool(stale_sources)
        stale_minutes = None
        stale_error = None
        if stale_sources:
            worst = max(stale_sources, key=lambda s: (now_ts - (s.last_ok_at or now_ts)))
            stale_minutes = worst.stale_minutes(now_ts)
            stale_error = worst.last_error

        ok_times = [s.last_ok_at for s in self._sources.values() if s.last_ok_at is not None]
        updated_txt = datetime.fromtimestamp(max(ok_times)).strftime("%H:%M") if ok_times else ""

        return WidgetViewModel(
            pools=pools,
            focus=focus,
            advice=advice,
            is_stale=is_stale,
            stale_minutes=stale_minutes,
            stale_error=stale_error,
            updated_time_text=updated_txt,
        )


def _pick_focus(active: List[PoolView]) -> Optional[PoolView]:
    if not active:
        return None
    bursts = [p for p in active if p.status == "burst"]
    if bursts:
        return min(bursts, key=lambda p: p.five_hour_remain_pct if p.five_hour_remain_pct is not None else 100.0)

    def deficit(p: PoolView) -> float:
        r = p.runway_days if p.runway_days is not None else 0.0
        rw = p.reset_weekly_days if p.reset_weekly_days is not None else 0.0
        return r - rw

    fasts = [p for p in active if p.status == "fast"]
    if fasts:
        return min(fasts, key=deficit)
    tights = [p for p in active if p.status == "tight"]
    if tights:
        return min(tights, key=deficit)
    return min(active, key=lambda p: p.weekly_remain_pct if p.weekly_remain_pct is not None else 100.0)


def _best_alt(active: List[PoolView], exclude_id: str) -> Optional[PoolView]:
    cands = [p for p in active if p.pool_id != exclude_id and p.status == "ok"]
    if not cands:
        return None

    def headroom(p: PoolView) -> float:
        r = min(p.runway_days, 99.0) if p.runway_days is not None else 99.0
        rw = p.reset_weekly_days if p.reset_weekly_days is not None else 0.0
        return r - rw

    return max(cands, key=headroom)


def _build_advice(active: List[PoolView], focus: PoolView) -> Optional[str]:
    alt = _best_alt(active, focus.pool_id)
    if focus.status == "burst":
        head = f"{focus.reset_5h_text}后恢复" if focus.reset_5h_text else "稍后恢复"
        return f"{head} · 可先用 {alt.short_label}" if alt else head
    if focus.status == "fast":
        head = "按现在的速度撑不到重置"
        return f"{head} · 可多用 {alt.short_label}" if alt else head
    if focus.status == "tight":
        head = "当前节奏略紧"
        return f"{head} · 可多用 {alt.short_label}" if alt else head
    return None


def build_trend_series(
    vm: WidgetViewModel,
    raw_trend: Dict[str, List[Tuple[float, float]]],
    span_sec: float,
    now: Optional[float] = None,
) -> Dict[str, List[Tuple[float, float]]]:
    """为三池重叠余量走势图拼装 [now - span_sec, now] 内的 (ts, remain_pct) 序列。

    若某个池子的当前周窗口起点落在展示区间内且早于首次轮询样本，自动补上
    (window_start_ts, 100.0) 真实开窗满额锚点，并追加当前实时余量点。
    """
    now_ts = time.time() if now is None else now
    cut = now_ts - max(60.0, span_sec)
    out: Dict[str, List[Tuple[float, float]]] = {}
    for pv in vm.pools:
        if pv.pool_id not in POOL_ORDER:
            continue
        pts = [(float(t), float(r)) for t, r in raw_trend.get(pv.pool_id, []) if cut <= t <= now_ts + 5.0]
        w_start = pv.window_start_ts
        if w_start is not None and cut <= w_start <= now_ts:
            post_open = [pt for pt in pts if pt[0] >= w_start]
            if not post_open or post_open[0][0] > w_start + 60.0:
                pre_open = [pt for pt in pts if pt[0] < w_start]
                pts = pre_open + [(w_start, 100.0)] + post_open
        if pv.weekly_remain_pct is not None:
            if not pts or now_ts > pts[-1][0] + 1.0:
                pts.append((now_ts, float(pv.weekly_remain_pct)))
            else:
                pts[-1] = (pts[-1][0], float(pv.weekly_remain_pct))
        out[pv.pool_id] = pts
    return out
