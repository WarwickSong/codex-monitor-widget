"""Codex 会话日志 token 统计：解析 ~/.codex/sessions，实测 1% 额度 ≈ 多少 token。"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from config import CODEX_DIR

SESSIONS_DIR = CODEX_DIR / "sessions"
RECENT_RETENTION_SEC = 2 * 3600  # 吞吐统计只保留最近 2 小时事件

# rollout-<ts>-<会话id>[_<续聊id>].jsonl：续聊文件的累计值包含前史，按首个 uuid 去重
_CONV_RE = re.compile(r"rollout-[\dT:-]+-([0-9a-f-]{36})(?:_[0-9a-f-]{36})?\.jsonl$")

# {path: (mtime_ns, size, SessionTokens)} 进程内缓存，跨轮询只增量读变动文件
_CACHE: dict[str, tuple[int, int, Optional["SessionTokens"]]] = {}


@dataclass
class SessionTokens:
    end_ts: float                 # 会话内最后一个 token_count 的时间（epoch 秒）
    resets_at: Optional[int]      # 该时刻所属的额度窗口
    pct_end: Optional[float]      # 会话结束时的 used_percent
    input_t: int = 0              # 非缓存输入（含 cache_write）
    cached_t: int = 0             # 缓存命中输入
    output_t: int = 0             # 输出（含 reasoning）
    thread_id: Optional[str] = None
    parent_id: Optional[str] = None
    token_recs: list = field(default_factory=list)   # (ts, turn_id, output_tokens)
    model_items: list = field(default_factory=list)  # (end_ts, turn_id, 秒)
    count_samples: list = field(default_factory=list)  # (ts, pct, resets_at, 输入, 缓存, 输出)

    @property
    def total(self) -> int:
        return self.input_t + self.cached_t + self.output_t


def _evt_ts(evt: dict) -> Optional[float]:
    try:
        return datetime.fromisoformat(
            evt["timestamp"].replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError, TypeError):
        return None


def _parse_count_line(line: str):
    """单行 → (ts, 累计用量, used%, resets_at, 本次用量)，非 token_count 行返回 None。"""
    if '"token_count"' not in line or '"total_token_usage"' not in line:
        return None
    try:
        evt = json.loads(line)
        payload = evt.get("payload", {})
        if payload.get("type") != "token_count":
            return None
        info = payload.get("info", {})
        total = info.get("total_token_usage") or {}
        rate = payload.get("rate_limits") or {}
        primary = rate.get("primary") or {}
        ts = datetime.fromisoformat(evt["timestamp"].replace("Z", "+00:00")).timestamp()
        return (
            ts,
            total,
            primary.get("used_percent"),
            primary.get("resets_at"),
            info.get("last_token_usage") or {},
        )
    except (ValueError, KeyError, TypeError):
        return None


def session_totals(path: Path, since_ts: float = 0.0) -> Optional[SessionTokens]:
    """一个 rollout 文件 → 会话汇总 + 近期逐次输出与模型生成时长。"""
    first = last = None
    thread_id = parent_id = None
    token_recs: list = []
    model_items: list = []
    count_samples: list = []
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"session_meta"' in line:
                    try:
                        evt = json.loads(line)
                    except ValueError:
                        continue
                    if evt.get("type") != "session_meta":
                        continue
                    pay = evt.get("payload") or {}
                    thread_id = pay.get("id") or thread_id
                    parent_id = pay.get("parent_thread_id") or parent_id
                    src = pay.get("source")
                    if isinstance(src, dict):
                        spawn = (src.get("subagent") or {}).get("thread_spawn") or {}
                        parent_id = parent_id or spawn.get("parent_thread_id")
                    continue
                if '"token_usage_record"' in line:
                    try:
                        evt = json.loads(line)
                    except ValueError:
                        continue
                    if evt.get("type") != "token_usage_record":
                        continue
                    ts = _evt_ts(evt)
                    if ts is None or ts < since_ts:
                        continue
                    pay = evt.get("payload") or {}
                    usage = pay.get("usage") or {}
                    token_recs.append(
                        (ts, pay.get("turn_id") or "", int(usage.get("output_tokens", 0))))
                    thread_id = thread_id or pay.get("thread_id")
                    continue
                if '"item_completed"' in line:
                    try:
                        evt = json.loads(line)
                    except ValueError:
                        continue
                    pay = evt.get("payload") or {}
                    if pay.get("type") != "item_completed":
                        continue
                    if (pay.get("item") or {}).get("type") not in ("Reasoning", "AgentMessage"):
                        continue
                    started, done = pay.get("started_at_ms"), pay.get("completed_at_ms")
                    if not (started and done and done > started):
                        continue
                    end_ts = done / 1000.0
                    if end_ts < since_ts:
                        continue
                    model_items.append(
                        (end_ts, pay.get("turn_id") or "", (done - started) / 1000.0))
                    continue
                parsed = _parse_count_line(line)
                if parsed is None:
                    continue
                ts_p, _, pct_p, resets_p, last_usage = parsed
                if last_usage and pct_p is not None and resets_p is not None:
                    count_samples.append((
                        ts_p, float(pct_p), int(resets_p),
                        int(last_usage.get("input_tokens", 0)),
                        int(last_usage.get("cached_input_tokens", 0)),
                        int(last_usage.get("output_tokens", 0)),
                    ))
                if first is None:
                    first = parsed
                last = parsed
    except OSError:
        return None
    if last is None:
        return None
    _, total, pct_end, resets_at, _ = last
    cached = int(total.get("cached_input_tokens", 0))
    inp = (max(0, int(total.get("input_tokens", 0)) - cached)
           + int(total.get("cache_write_input_tokens", 0)))
    return SessionTokens(
        end_ts=last[0],
        resets_at=resets_at,
        pct_end=pct_end,
        input_t=int(inp),
        cached_t=cached,
        output_t=int(total.get("output_tokens", 0)),
        thread_id=thread_id,
        parent_id=parent_id,
        token_recs=token_recs,
        model_items=model_items,
        count_samples=count_samples,
    )


def refresh(sessions_dir: Path = SESSIONS_DIR) -> list[SessionTokens]:
    """增量扫描目录，返回会话汇总（mtime 缓存 + 续聊链去重，取链上最新文件）。"""
    if not sessions_dir.exists():
        return []
    since_ts = time.time() - RECENT_RETENTION_SEC
    per_conv: dict[str, SessionTokens] = {}
    live_paths = set()
    for path in sessions_dir.rglob("rollout-*.jsonl"):
        key = str(path)
        live_paths.add(key)
        try:
            st = path.stat()
        except OSError:
            continue
        sig = (st.st_mtime_ns, st.st_size)
        cached = _CACHE.get(key)
        if cached and (cached[0], cached[1]) == sig:
            sess = cached[2]
        else:
            sess = session_totals(path, since_ts)
            _CACHE[key] = (*sig, sess)
        if sess is None:
            continue
        m = _CONV_RE.search(path.name)
        conv_id = m.group(1) if m else key
        # 同一会话链：只保留结束最晚的文件（其累计值已包含前史）
        if conv_id not in per_conv or sess.end_ts > per_conv[conv_id].end_ts:
            per_conv[conv_id] = sess
    for stale in set(_CACHE) - live_paths:
        del _CACHE[stale]
    return sorted(per_conv.values(), key=lambda s: s.end_ts)


def window_usage(sessions: list[SessionTokens], window_start_ts: float):
    """当前窗口内的 token 合计 → (输入, 缓存命中, 输出)。"""
    in_ = cached = out = 0
    for s in sessions:
        if s.end_ts >= window_start_ts:
            in_ += s.input_t
            cached += s.cached_t
            out += s.output_t
    return in_, cached, out


def cache_hit_rate(in_: int, cached: int) -> Optional[float]:
    """缓存命中率：cached ÷ (非缓存输入 + 缓存输入)。"""
    denom = in_ + cached
    return cached / denom if denom else None


def inference_stats(sessions: list[SessionTokens], window_min: float = 60.0,
                    now: Optional[float] = None) -> dict:
    """近 N 分钟的推理吞吐：按根对话汇总输出 token ÷ 模型生成时长，再对对话取平均。

    子代理线程归入其父对话；分母只含 Reasoning/AgentMessage 的生成时长，
    不含工具执行、请求等待和挂机时间。
    """
    now = time.time() if now is None else now
    cut = now - window_min * 60
    parent = {s.thread_id: s.parent_id for s in sessions if s.thread_id}

    def root(thread: Optional[str]) -> Optional[str]:
        seen = set()
        while thread and parent.get(thread) and thread not in seen:
            seen.add(thread)
            thread = parent[thread]
        return thread

    turns: dict[tuple, list] = {}  # (thread, turn) -> [输出 token, 生成秒数]
    for s in sessions:
        for ts, turn_id, out in s.token_recs:
            if ts < cut:
                continue
            d = turns.setdefault((s.thread_id, turn_id), [0, 0.0])
            d[0] += out
        for end_ts, turn_id, secs in s.model_items:
            if end_ts < cut:
                continue
            d = turns.setdefault((s.thread_id, turn_id), [0, 0.0])
            d[1] += secs

    convs: dict[str, list] = {}  # 根对话 -> [输出 token, 生成秒数]
    for (thread, _), (out, secs) in turns.items():
        r = root(thread)
        if not r or out <= 0 or secs <= 0:
            continue
        c = convs.setdefault(r, [0, 0.0])
        c[0] += out
        c[1] += secs

    rates = [out / secs for out, secs in convs.values() if secs > 0]
    if not rates:
        return {"rate": None, "convs": 0}
    return {
        "rate": sum(rates) / len(rates),
        "convs": len(rates),
        "out": sum(out for out, _ in convs.values()),
        "secs": sum(secs for _, secs in convs.values()),
        "window_min": window_min,
    }


def fit_tokens_per_pct(sessions: list[SessionTokens]) -> Optional[float]:
    """实测拟合：1% 额度 ≈ 多少 token。

    用 token_count 里的“本次用量”（input 已含缓存，output 含 reasoning），
    按 resets_at 归入额度周期（容差 15 分钟），按时间累积成
    (累计 token, used_percent) 轨迹，再做带截距的最小二乘：
    pct = a + b × token，1% ≈ 1 / b。
    只取最近一个有足够跨度的周期，避免跨周和并发会话污染。
    """
    samples = []
    for s in sessions:
        for ts, pct, resets, inp, cached, out in s.count_samples:
            samples.append((resets, ts, pct, inp + out))
    if not samples:
        return None

    # 同一次重置的 resets_at 可能抖动几秒，按 15 分钟合并成同一周期
    groups: dict[int, list] = {}
    for resets, ts, pct, total in samples:
        groups.setdefault(round(resets / 900), []).append((ts, pct, total))

    def fit(rows: list) -> Optional[float]:
        rows = sorted(rows, key=lambda x: x[0])
        # 百分比的小幅抖动（≤2%）视为服务端抖动；真正的周期重置才会跌很多
        segments: list = []
        cur: list = []
        cum = 0.0
        prev_pct = None
        for _, pct, total in rows:
            if prev_pct is not None and pct < prev_pct - 2.0:
                if cur:
                    segments.append(cur)
                cur = []
                cum = 0.0
            cum += total
            cur.append((cum, pct))
            prev_pct = pct
        if cur:
            segments.append(cur)

        best = None  # (跨度, R²) -> token/1%
        for pts in segments:
            if len(pts) < 3:
                continue
            p_lo = min(p for _, p in pts)
            p_hi = max(p for _, p in pts)
            if p_hi - p_lo < 2.0:
                continue
            n = len(pts)
            mean_c = sum(c for c, _ in pts) / n
            mean_p = sum(p for _, p in pts) / n
            var_c = sum((c - mean_c) ** 2 for c, _ in pts)
            cov = sum((c - mean_c) * (p - mean_p) for c, p in pts)
            if var_c <= 0 or cov <= 0:
                continue
            b = cov / var_c  # pct / token
            ss = sum((p - (mean_p + b * (c - mean_c))) ** 2 for c, p in pts)
            ss0 = sum((p - mean_p) ** 2 for _, p in pts)
            r2 = 1 - ss / ss0 if ss0 else 0
            if r2 < 0.8:
                continue
            score = (p_hi - p_lo, r2)
            if best is None or score > best[0]:
                best = (score, 1.0 / b)
        return best[1] if best else None

    for key in sorted(groups, key=lambda k: -max(x[0] for x in groups[k])):
        rate = fit(groups[key])
        if rate:
            return rate
    return None


def fmt_tok(n: float) -> str:
    if n >= 1e8:
        return f"{n / 1e8:.2f}亿"
    if n >= 1e4:
        return f"{n / 1e4:.0f}万"
    return f"{int(n)}"
