"""双口径额度预估：纯函数，无 IO、无 Qt 依赖。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

MIN_ELAPSED_H = 0.5  # 防除零下限
MIN_STABLE_SPAN_H = 3 * 24  # 当前窗口满 3 天才单独使用；否则和上一周期合并
RESET_DROP_PCT = 8.0  # 较当前高水位回落 >=8%（或从 >=5% 归零）视为真实重置/退还


@dataclass(frozen=True)
class Scenario:
    rate_per_hour: float      # 该口径消耗速率 %/h
    end_remaining_pct: float  # 到重置时预计剩余%（负数 = 超支）
    hours_left: float         # 剩余额度按此速率还能用多少小时
    days_left: float          # hours_left / 24


@dataclass(frozen=True)
class Forecast:
    rate_all: float           # 全时段平均速率 %/h
    rate_wd: float            # 工作日小时速率 %/h
    remaining_all_h: float    # 距重置全部小时
    remaining_wd_h: float     # 距重置工作日小时
    working_day: Scenario     # 工作日节奏（只在周一~五用）
    every_day: Scenario       # 每天都用（含周末）
    fallback_wd: bool         # 速率是否来自样本不足的保守回退


def working_hours_between(start: datetime, end: datetime) -> float:
    """[start, end) 区间内周一~周五的小时数（本地时间，按整天 24h 计）。"""
    if end <= start:
        return 0.0
    total = 0.0
    day = start.date()
    last = (end - timedelta(seconds=1)).date()
    while day <= last:
        if day.weekday() < 5:
            day_start = datetime.combine(day, datetime.min.time())
            lo = max(start, day_start)
            hi = min(end, day_start + timedelta(days=1))
            if hi > lo:
                total += (hi - lo).total_seconds() / 3600
        day += timedelta(days=1)
    return total


def _window_rate(samples, start: datetime, end: datetime, include_end: bool):
    """一个额度窗口内的 (总消耗%, 工作日消耗%, 观测小时, 工作日小时)。

    采用高水位线累加：忽略服务端多副本缓存造成的微幅来回抖动（避免虚增消耗）；
    较当前高水位回落 >= RESET_DROP_PCT 或从 >=5% 跌回 <=0.5% 视为真实重置/退还，
    从新低点重新起算增量。
    """
    if include_end:
        pts = [(t, u) for t, u in samples if start <= t <= end]
    else:
        pts = [(t, u) for t, u in samples if start <= t < end]
    pts.sort()
    if len(pts) < 2:
        return None
    span_h = (pts[-1][0] - pts[0][0]).total_seconds() / 3600
    if span_h < MIN_ELAPSED_H:
        return None
    total = wd = 0.0
    peak = pts[0][1]
    for (t1, u1), (t2, u2) in zip(pts, pts[1:]):
        if u2 > peak:
            delta = u2 - peak
            total += delta
            mid = t1 + (t2 - t1) / 2
            if mid.weekday() < 5:
                wd += delta
            peak = u2
        elif (peak - u2) >= RESET_DROP_PCT or (u2 <= 0.5 and peak >= 5.0):
            peak = u2
    wd_h = working_hours_between(pts[0][0], pts[-1][0])
    if total <= 0 or wd_h <= 0:
        return None
    return total, wd, span_h, wd_h


def _pooled_rates(samples, window_start: datetime, window_minutes: int, now: datetime):
    """当前窗口 + 上一窗口合并后的 (全时段速率, 工作日速率)。

    当前窗口不足 3 天时和上一周期合并，避免首日爆发被直接外推；
    合并只累加正增量，跨周重置的负跳变不会进入分子。
    """
    prev_start = window_start - timedelta(minutes=window_minutes)
    cur = _window_rate(samples, window_start, now, include_end=True)
    prev = _window_rate(samples, prev_start, window_start, include_end=False)
    if cur and cur[2] >= MIN_STABLE_SPAN_H:
        parts = [cur]
    elif prev:
        parts = [p for p in (cur, prev) if p]
    else:
        return None
    if not parts:
        return None
    total = sum(p[0] for p in parts)
    wd = sum(p[1] for p in parts)
    span = sum(p[2] for p in parts)
    wd_h = sum(p[3] for p in parts)
    if total <= 0 or span <= 0 or wd_h <= 0:
        return None
    return total / span, wd / wd_h


def forecast(used_pct, resets_at, window_minutes, now=None, history_samples=None):
    """计算双口径预估。

    used_pct: 窗口已用%；resets_at: 重置时刻；window_minutes: 窗口长度；
    history_samples: [(datetime, used_pct)]，用于估计实际速率。
    两个口径使用同一段（当前 + 必要时上一周期）样本，只累加正增量。
    """
    now = now or datetime.now()
    used = max(0.0, min(100.0, float(used_pct)))
    window_start = resets_at - timedelta(minutes=window_minutes)

    raw_all_h = (now - window_start).total_seconds() / 3600
    raw_wd_h = working_hours_between(window_start, now)
    is_multi_day = window_minutes >= 1440
    # 跨天窗口无历史样本时，至少按 1 个完整昼夜（24h）做分母，避免开窗几小时的活跃会话被放大成全天连轴转
    elapsed_all_h = max(raw_all_h, 24.0 if is_multi_day else MIN_ELAPSED_H)
    if raw_wd_h <= 0.0:
        # 周末首次开窗尚无工作日观测时长，回退到全天速率，避免除以 0.5h 爆炸
        elapsed_wd_h = elapsed_all_h
    elif is_multi_day:
        elapsed_wd_h = max(raw_wd_h, min(elapsed_all_h, 12.0))
    else:
        elapsed_wd_h = max(raw_wd_h, MIN_ELAPSED_H)
    rate_all = used / elapsed_all_h
    rate_wd = used / elapsed_wd_h  # 保守回退：全部消耗视为工作日发生
    fallback_wd = True
    if history_samples:
        pooled = _pooled_rates(history_samples, window_start, window_minutes, now)
        if pooled is not None:
            rate_all, rate_wd = pooled
            fallback_wd = False

    remaining_all_h = max((resets_at - now).total_seconds() / 3600, 0.0)
    remaining_wd_h = working_hours_between(now, resets_at)
    remain_quota = 100.0 - used

    def scenario(rate, remaining_h):
        end_rem = remain_quota - rate * remaining_h
        hours_left = remain_quota / rate if rate > 0 else float("inf")
        return Scenario(rate, end_rem, hours_left, hours_left / 24)

    return Forecast(
        rate_all=rate_all,
        rate_wd=rate_wd,
        remaining_all_h=remaining_all_h,
        remaining_wd_h=remaining_wd_h,
        working_day=scenario(rate_wd, remaining_wd_h),
        every_day=scenario(rate_all, remaining_all_h),
        fallback_wd=fallback_wd,
    )
