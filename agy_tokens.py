"""Antigravity 桌面会话日志统计：读取 transcript.jsonl，计算 token、模型速度与 1% 校准。

已知限制（见 docs/2026-12-26-multi-pool-widget-design.md 第 2.3/2.4 节）：
- transcript.jsonl 格式没有官方文档，升级后可能变化；读取或解析失败时只隐藏 token 数据，
  不影响额度百分比显示。
- 仅在 PLANNER_RESPONSE(status=DONE, tool_calls 非空) 紧邻 GENERIC 时用时间戳差估算
  生成速度，其中包含输入读取与思考耗时，因此 tok/s 为近似值。
- input_tokens 已是非缓存输入，不能再减去 cache_read_tokens。
"""
from __future__ import annotations

import json
import math
import statistics
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from config import ANTIGRAVITY_BRAIN_DIR
from tokens import MIN_RATE_OUT, MIN_RATE_SECS, _cum_at, _window_bucket, pretty_model_name

# {path: (mtime_ns, size, TranscriptTokens)} 进程内增量缓存
_AGY_CACHE: dict[str, tuple[int, int, Optional["TranscriptTokens"]]] = {}


def classify_agy_model(raw_model: Optional[str]) -> Optional[str]:
    """把 Antigravity transcript 里的模型 ID 归入额度池。"""
    if not raw_model or not isinstance(raw_model, str):
        return None
    low = raw_model.strip().lower()
    if low.startswith("gemini") or low.startswith("orchestrator"):
        return "gemini"
    if low.startswith(("claude", "gpt", "o1", "o3", "o4")):
        return "claude"
    return None


def _iso_ts(value: Optional[str]) -> Optional[float]:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


@dataclass
class TranscriptTokens:
    conv_id: str
    end_ts: float
    # (ts, pool_id, raw_model, in_t, cached_t, out_t)
    steps: list = field(default_factory=list)
    # (end_ts, pool_id, raw_model, out_t, secs)
    speed_recs: list = field(default_factory=list)


def parse_transcript(path: Path, conv_id: Optional[str] = None) -> Optional[TranscriptTokens]:
    """解析单个 Antigravity transcript.jsonl；损坏行跳过，读失败返回 None。"""
    rows: list[dict] = []
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        rows.append(obj)
                except ValueError:
                    continue
    except OSError:
        return None

    steps: list = []
    speed_recs: list = []
    end_ts = 0.0
    for i, row in enumerate(rows):
        if row.get("type") != "PLANNER_RESPONSE":
            continue
        raw_model = row.get("model")
        pool_id = classify_agy_model(raw_model)
        if pool_id is None:
            continue
        start_ts = _iso_ts(row.get("created_at"))
        if start_ts is None:
            continue
        in_t = int(row.get("input_tokens") or 0)
        cached_t = int(row.get("cache_read_tokens") or 0)
        out_t = int(row.get("output_tokens") or 0)

        nxt = rows[i + 1] if i + 1 < len(rows) else None
        nxt_is_generic = bool(nxt and nxt.get("type") == "GENERIC")
        nxt_ts = _iso_ts(nxt.get("created_at")) if nxt_is_generic else None

        bill_ts = max(start_ts, nxt_ts) if nxt_ts is not None else start_ts
        end_ts = max(end_ts, bill_ts)
        steps.append((bill_ts, pool_id, raw_model, in_t, cached_t, out_t))

        if (
            row.get("status") == "DONE"
            and bool(row.get("tool_calls"))
            and nxt_is_generic
            and nxt_ts is not None
        ):
            secs = nxt_ts - start_ts
            if secs > 0 and out_t > 0:
                speed_recs.append((nxt_ts, pool_id, raw_model, out_t, secs))

    if not steps:
        return None
    cid = conv_id or path.parent.parent.parent.name or str(path)
    return TranscriptTokens(conv_id=cid, end_ts=end_ts, steps=steps, speed_recs=speed_recs)


def refresh_agy_tokens(brain_dir: Path = ANTIGRAVITY_BRAIN_DIR) -> list[TranscriptTokens]:
    """增量扫描 Antigravity 桌面端 brain/ 目录下的 transcript.jsonl。"""
    try:
        if not brain_dir.exists():
            return []
        entries = list(brain_dir.iterdir())
    except OSError:
        return []

    out: list[TranscriptTokens] = []
    live_paths: set[str] = set()
    for child in entries:
        try:
            if not child.is_dir():
                continue
            log_path = child / ".system_generated" / "logs" / "transcript.jsonl"
            if not log_path.is_file():
                continue
            st = log_path.stat()
        except OSError:
            continue
        key = str(log_path)
        live_paths.add(key)
        sig = (st.st_mtime_ns, st.st_size)
        cached = _AGY_CACHE.get(key)
        if cached and (cached[0], cached[1]) == sig:
            tr = cached[2]
        else:
            tr = parse_transcript(log_path, conv_id=child.name)
            _AGY_CACHE[key] = (*sig, tr)
        if tr is not None:
            out.append(tr)
    for stale in set(_AGY_CACHE) - live_paths:
        del _AGY_CACHE[stale]
    return sorted(out, key=lambda t: t.end_ts)


def agy_window_usage(
    transcripts: list[TranscriptTokens],
    pool_id: str,
    window_start_ts: float,
) -> tuple[int, int, int]:
    """指定池子在当前窗口内的 token 合计 → (非缓存输入, 缓存命中, 输出)。"""
    in_ = cached = out = 0
    for tr in transcripts:
        for ts, p_id, _model, i_t, c_t, o_t in tr.steps:
            if p_id == pool_id and ts >= window_start_ts:
                in_ += i_t
                cached += c_t
                out += o_t
    return in_, cached, out


def _collect_speed_buckets(
    transcripts: list[TranscriptTokens],
    pool_id: str,
    cut_ts: float,
    now_ts: float,
) -> dict[tuple[str, str], list]:
    buckets: dict[tuple[str, str], list] = {}
    for tr in transcripts:
        for ts, p_id, raw_model, out_t, secs in tr.speed_recs:
            if p_id != pool_id or ts < cut_ts or ts > now_ts or out_t <= 0 or secs <= 0:
                continue
            pretty = pretty_model_name(raw_model) or raw_model
            b = buckets.setdefault((tr.conv_id, pretty), [0, 0.0, ts])
            b[0] += out_t
            b[1] += secs
            b[2] = max(b[2], ts)
    return {k: v for k, v in buckets.items() if v[1] >= MIN_RATE_SECS and v[0] >= MIN_RATE_OUT}


def agy_inference_stats(
    transcripts: list[TranscriptTokens],
    pool_id: str,
    window_min: float = 60.0,
    fallback_min: float = 24 * 60.0,
    now: Optional[float] = None,
) -> dict:
    """统计指定池子最近一次响应模型的近似吞吐（不混平均不同模型，如 Helium 与 Carbon）。"""
    now_ts = time.time() if now is None else now
    valid = _collect_speed_buckets(transcripts, pool_id, now_ts - window_min * 60.0, now_ts)
    if not valid and fallback_min > window_min:
        valid = _collect_speed_buckets(transcripts, pool_id, now_ts - fallback_min * 60.0, now_ts)

    latest_step_ts: dict[str, float] = {}
    last_ts = -1.0
    last_pretty = None
    for tr in transcripts:
        for ts, p_id, raw_model, _i, _c, _o in tr.steps:
            if p_id == pool_id and ts <= now_ts:
                pretty = pretty_model_name(raw_model) or raw_model
                latest_step_ts[pretty] = max(latest_step_ts.get(pretty, -1.0), ts)
                if ts >= last_ts:
                    last_ts = ts
                    last_pretty = pretty

    if not valid:
        return {"rate": None, "model": last_pretty, "convs": 0}

    model_meta: dict[str, list] = {}  # pretty -> [latest_ts, total_out]
    for (_cid, pretty), (out_t, _secs, rec_ts) in valid.items():
        m = model_meta.setdefault(pretty, [-1.0, 0])
        m[0] = max(m[0], rec_ts, latest_step_ts.get(pretty, -1.0))
        m[1] += out_t
    chosen = max(model_meta, key=lambda p: (model_meta[p][0], model_meta[p][1]))
    rates = [out_t / secs for (_cid, pretty), (out_t, secs, _ts) in valid.items() if pretty == chosen]
    return {
        "rate": statistics.median(rates),
        "model": chosen,
        "convs": len(rates),
    }


def agy_calibration(
    transcripts: list[TranscriptTokens],
    pool_id: str,
    raw_history: list[tuple[float, float, int]],
    buckets: int = 8,
    limit: int = 100,
) -> dict:
    """将 agy usage 轮询百分比轨迹与 transcript.jsonl 的净有效 token（非缓存输入 + 输出）增量对齐。"""
    step_events: list[tuple[float, int]] = []
    for tr in transcripts:
        for ts, p_id, _model, in_t, cached_t, out_t in tr.steps:
            if p_id == pool_id:
                tot = in_t + out_t
                if tot > 0:
                    step_events.append((ts, tot))
    step_events.sort()

    groups: dict[int, list[tuple[float, float]]] = {}
    for poll_ts, used_pct, resets_at in raw_history:
        groups.setdefault(round(resets_at / 900), []).append((float(poll_ts), float(used_pct)))

    series: list[dict] = []
    latest_pts: list[tuple[float, float]] = []
    latest_poll_ts = -1.0

    for key in sorted(groups):
        polls = sorted(groups[key], key=lambda x: x[0])
        if len(polls) < 2:
            continue
        cum = 0.0
        run_p = polls[0][1]
        pts = [(0.0, run_p)]
        ev_idx = 0
        n_ev = len(step_events)
        t_prev = polls[0][0]
        while ev_idx < n_ev and step_events[ev_idx][0] <= t_prev:
            ev_idx += 1
        for t_cur, pct in polls[1:]:
            while ev_idx < n_ev and step_events[ev_idx][0] <= t_cur:
                cum += step_events[ev_idx][1]
                ev_idx += 1
            run_p = max(run_p, pct)
            pts.append((cum, run_p))
            t_prev = t_cur

        bottom, top = pts[0][1], pts[-1][1]
        k0 = int(math.ceil(bottom))
        k1 = int(math.floor(top)) - 1
        win_pts: list[dict] = []
        for k in range(k0, k1 + 1):
            v = _window_bucket(pts, k)
            if v > 0:
                win_pts.append({"v": v, "w": key})
        if len(win_pts) < 2 and (top - bottom) >= 1.0:
            win_pts = []
            cur_p = bottom
            while cur_p + 1.0 <= top + 1e-9:
                v = _cum_at(pts, cur_p + 1.0) - _cum_at(pts, cur_p)
                if v > 0:
                    win_pts.append({"v": v, "w": key})
                cur_p += 1.0
        series.extend(win_pts)

        if polls[-1][0] >= latest_poll_ts:
            latest_poll_ts = polls[-1][0]
            latest_pts = pts

    if len(latest_pts) < 2:
        return {
            "per_pct_last": None,
            "per_pct_med": None,
            "eq_series": series[-limit:],
            "calibrating_tokens": int(latest_pts[-1][0]) if latest_pts else 0,
            "calibrating_span": 0.0,
        }

    bottom, top = latest_pts[0][1], latest_pts[-1][1]
    span = top - bottom
    if span < 1.0:
        return {
            "per_pct_last": None,
            "per_pct_med": None,
            "eq_series": series[-limit:],
            "calibrating_tokens": int(latest_pts[-1][0]),
            "calibrating_span": span,
        }

    last = (
        _window_bucket(latest_pts, int(math.floor(top)) - 1)
        if top == int(top)
        else _cum_at(latest_pts, top) - _cum_at(latest_pts, top - 1.0)
    )
    vals = []
    k = 1
    while k <= buckets and top - k >= bottom:
        vals.append(_cum_at(latest_pts, top - k + 1) - _cum_at(latest_pts, top - k))
        k += 1
    med = statistics.median(vals) if vals else None
    return {
        "per_pct_last": last if last > 0 else None,
        "per_pct_med": med if (med is not None and med > 0) else None,
        "eq_series": series[-limit:],
        "calibrating_tokens": int(latest_pts[-1][0]),
        "calibrating_span": span,
    }
