"""Codex 会话日志 token 统计：解析 ~/.codex/sessions，实测 1% 额度 ≈ 多少 token。"""
from __future__ import annotations

import json
import math
import re
import statistics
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
_CLAUDE_MODEL_RE = re.compile(r"claude-(opus|sonnet|haiku)-(\d+)(?:-(\d+))?", re.IGNORECASE)
_EFFORT_SUFFIX_RE = re.compile(r"-(?:high|medium|low|xhigh|max|thinking)$", re.IGNORECASE)

# {path: (mtime_ns, size, SessionTokens)} 进程内缓存，跨轮询只增量读变动文件
_CACHE: dict[str, tuple[int, int, Optional["SessionTokens"]]] = {}


def pretty_model_name(raw: Optional[str]) -> Optional[str]:
    """把内部模型 ID 整理成适合放在紧凑行里的短名称。"""
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    low = s.lower()
    if "gemini" in low or low.startswith("orchestrator"):
        for token, label in (
            ("flash-lite", "Flash-Lite"),
            ("flash_lite", "Flash-Lite"),
            ("neon", "Neon"),
            ("carbon", "Carbon"),
            ("helium", "Helium"),
            ("hydrogen", "Hydrogen"),
            ("flash", "Flash"),
        ):
            if token in low:
                return label
    m = _CLAUDE_MODEL_RE.search(low)
    if m:
        family = m.group(1).capitalize()
        major, minor = m.group(2), m.group(3)
        return f"{family} {major}.{minor}" if minor else f"{family} {major}"
    cleaned = _EFFORT_SUFFIX_RE.sub("", s)
    clow = cleaned.lower()
    if clow.startswith("gpt-"):
        rest = cleaned[4:]
        if rest.lower().endswith("-codex"):
            return f"GPT-{rest[:-6]} Codex"
        return f"GPT-{rest}"
    return cleaned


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
    thread_source: Optional[str] = None
    model: Optional[str] = None
    token_recs: list = field(default_factory=list)   # (ts, turn_id, output_tokens, 响应生成秒数)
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


_RESPONSE_START_TYPES = {
    "reasoning", "custom_tool_call", "function_call", "local_shell_call",
    "web_search_call", "compaction",
}
_ITEM_COMPLETED_START_TYPES = {"Reasoning", "AgentMessage", "ContextCompaction"}
_REQUEST_DISPATCH_TYPES = frozenset({
    "custom_tool_call_output", "function_call_output", "local_shell_call_output",
})
MAX_TURN_SECS = 600.0  # 单步超过 10 分钟视为睡眠/异常中断，不计入速率


def session_totals(path: Path, since_ts: float = 0.0) -> Optional[SessionTokens]:
    """一个 rollout 文件 → 会话汇总 + 近期逐次输出与响应生成时长。

    每个 token_usage_record 对应一次模型响应。响应起点优先取该次请求发出事件
    （用户消息或工具结果回传事件）的 timestamp，避免 gpt-6.3-astra 这类先在服务端
    思考/缓冲再集中吐出输出项的模型把生成时长严重低估；若缺少请求发出事件，
    再退回输出项最早的 create_time / started_at_ms。
    """
    first = last = None
    thread_id = parent_id = None
    thread_source = None
    model = None
    token_recs: list = []
    count_samples: list = []
    pending_starts: list = []
    req_start_ts: Optional[float] = None
    last_usage_ts: Optional[float] = None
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
                    thread_source = pay.get("thread_source") or thread_source
                    model = pay.get("model") or model
                    src = pay.get("source")
                    if isinstance(src, dict):
                        spawn = (src.get("subagent") or {}).get("thread_spawn") or {}
                        parent_id = parent_id or spawn.get("parent_thread_id")
                    continue
                if '"turn_context"' in line:
                    try:
                        evt = json.loads(line)
                    except ValueError:
                        continue
                    if evt.get("type") == "turn_context":
                        pay = evt.get("payload") or {}
                        model = pay.get("model") or model
                    continue
                if '"response_item"' in line:
                    try:
                        evt = json.loads(line)
                    except ValueError:
                        continue
                    if evt.get("type") != "response_item":
                        continue
                    pay = evt.get("payload") or {}
                    typ = pay.get("type")
                    if (typ == "message" and pay.get("role") == "user") or typ in _REQUEST_DISPATCH_TYPES:
                        evt_ts = _evt_ts(evt)
                        if evt_ts is not None:
                            req_start_ts = evt_ts
                        continue
                    if typ == "message":
                        if pay.get("role") != "assistant":
                            continue
                    elif typ not in _RESPONSE_START_TYPES:
                        continue
                    meta = pay.get("internal_chat_message_metadata_passthrough") or {}
                    created = meta.get("create_time")
                    if isinstance(created, (int, float)):
                        created = float(created)
                        if created > 1e11:  # 个别日志用毫秒
                            created /= 1000.0
                        pending_starts.append(created)
                    continue
                if '"token_usage_record"' in line:
                    try:
                        evt = json.loads(line)
                    except ValueError:
                        continue
                    if evt.get("type") != "token_usage_record":
                        continue
                    ts = _evt_ts(evt)
                    if ts is None:
                        continue
                    pay = evt.get("payload") or {}
                    usage = pay.get("usage") or {}
                    starts = [
                        t for t in pending_starts
                        if (last_usage_ts is None or t >= last_usage_ts) and t <= ts
                    ]
                    item_secs = ts - min(starts) if starts else 0.0
                    req_secs = 0.0
                    if (
                        req_start_ts is not None
                        and (last_usage_ts is None or req_start_ts >= last_usage_ts)
                        and 0.0 < (ts - req_start_ts) < MAX_TURN_SECS
                    ):
                        req_secs = ts - req_start_ts
                    secs = max(req_secs, item_secs)
                    if secs >= MAX_TURN_SECS:
                        secs = 0.0
                    pending_starts.clear()
                    req_start_ts = None
                    last_usage_ts = ts
                    if ts >= since_ts and secs > 0:
                        token_recs.append((
                            ts, pay.get("turn_id") or "",
                            int(usage.get("output_tokens", 0)), secs))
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
                    item_type = (pay.get("item") or {}).get("type")
                    if item_type == "UserMessage":
                        evt_ts = _evt_ts(evt)
                        if evt_ts is not None:
                            req_start_ts = evt_ts
                        continue
                    if item_type not in _ITEM_COMPLETED_START_TYPES:
                        continue
                    started = pay.get("started_at_ms")
                    if not started:
                        continue
                    pending_starts.append(started / 1000.0)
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
        thread_source=thread_source,
        model=model,
        token_recs=token_recs,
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


MIN_RATE_SECS = 3.0   # 生成时长太短的样本不足以代表稳定速率
MIN_RATE_OUT = 100    # 输出太少时噪声大


def inference_stats(sessions: list[SessionTokens], window_min: float = 60.0,
                    now: Optional[float] = None) -> dict:
    """近 N 分钟的推理吞吐：按根对话汇总输出 token ÷ 端到端响应生成时长。

    时长优先从用户消息或工具输出回传（请求发出）算到 token_usage_record，
    覆盖服务端思考与输出缓冲耗时（与 Antigravity 口径一致，避免
    gpt-6.3-astra 这类集中吐出输出项的模型把速度算虚高）；单步超过
    10 分钟的睡眠/中断样本会被忽略。内部安全复核
    （thread_source=guardian_review，另一个模型 codex-auto-review）不计入。
    普通子代理线程仍归入其父对话。剔除生成不足 3 秒或输出不足 100 token
    的短对话，并对有效对话取中位数，避免单次短响应把速率拉爆。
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

    convs: dict[str, list] = {}  # 根对话 -> [输出 token, 响应生成秒数]
    model_meta: dict[str, list] = {}  # raw_model -> [latest_ts, total_out]
    for s in sessions:
        if s.thread_source == "guardian_review":
            continue
        r = root(s.thread_id)
        if not r:
            continue
        for ts, _turn_id, out, secs in s.token_recs:
            if ts < cut or out <= 0 or secs <= 0:
                continue
            c = convs.setdefault(r, [0, 0.0])
            c[0] += out
            c[1] += secs
            if s.model:
                m = model_meta.setdefault(s.model, [-1.0, 0])
                m[0] = max(m[0], ts)
                m[1] += out

    chosen = max(model_meta, key=lambda k: (model_meta[k][0], model_meta[k][1])) if model_meta else None
    rates = [out / secs for out, secs in convs.values()
             if secs >= MIN_RATE_SECS and out >= MIN_RATE_OUT]
    if not rates:
        return {"rate": None, "convs": 0, "model": pretty_model_name(chosen)}
    return {
        "rate": statistics.median(rates),
        "convs": len(rates),
        "out": sum(out for out, _ in convs.values()),
        "secs": sum(secs for _, secs in convs.values()),
        "window_min": window_min,
        "model": pretty_model_name(chosen),
    }


def _samples_by_window(sessions: list[SessionTokens]) -> dict:
    """按 resets_at（15 分钟容差）分组 → [(ts, pct, 非缓存输入+输出)]。"""
    groups: dict[int, list] = {}
    for s in sessions:
        for ts, pct, resets, inp, cached, out in s.count_samples:
            net = max(0, inp - cached) + out
            groups.setdefault(round(resets / 900), []).append(
                (ts, float(pct), net))
    return groups


def _trajectory(rows: list) -> list:
    """(累计 token, 运行最大 used%) 轨迹；同窗口内的回落视为抖动。"""
    pts: list = []
    cum = 0.0
    run_pct: Optional[float] = None
    for _, pct, total in sorted(rows, key=lambda x: x[0]):
        cum += total
        run_pct = pct if run_pct is None else max(run_pct, pct)
        pts.append((cum, run_pct))
    return pts


def _cum_at(pts: list, target: float) -> float:
    """首次到达目标 used% 时的累计 token；不足/超出时取端点。"""
    if not pts:
        return 0.0
    if target <= pts[0][1]:
        return pts[0][0]
    if target > pts[-1][1]:
        return pts[-1][0]
    lo, hi = 0, len(pts) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if pts[mid][1] < target:
            lo = mid + 1
        else:
            hi = mid
    p1, c1 = pts[lo][1], pts[lo][0]
    if lo == 0 or p1 == target:
        return c1
    p0, c0 = pts[lo - 1][1], pts[lo - 1][0]
    if p1 == p0:
        return c1
    return c0 + (target - p0) / (p1 - p0) * (c1 - c0)


def _window_bucket(pts: list, k: int) -> float:
    """第 k 个 1% 区间 [k%, k+1%] 消耗的 token。"""
    return _cum_at(pts, k + 1) - _cum_at(pts, k)


def marginal_token_stats(sessions: list[SessionTokens],
                         buckets: int = 8) -> Optional[dict]:
    """最近 1% 额度实际换到了多少净有效 token，以及近 N 个 1% 的中位数。

    用 token_count 的“本次用量”按 非缓存输入 + 输出 计算
    （Codex 的 input_tokens 含 cached_input_tokens，需扣减；output 含 reasoning），
    只取最近一个额度窗口；同一窗口内百分比回落取运行最大值。
    """
    groups = _samples_by_window(sessions)
    if not groups:
        return None
    key = max(groups, key=lambda k: max(x[0] for x in groups[k]))
    pts = _trajectory(groups[key])
    if len(pts) < 2:
        return None

    top = pts[-1][1]
    bottom = pts[0][1]
    if top - bottom < 1.0:
        return None

    last = _window_bucket(pts, int(math.floor(top)) - 1) if top == int(top) else \
        _cum_at(pts, top) - _cum_at(pts, top - 1.0)
    vals = []
    k = 1
    while k <= buckets and top - k >= bottom:
        vals.append(_cum_at(pts, top - k + 1) - _cum_at(pts, top - k))
        k += 1
    med = statistics.median(vals) if vals else None
    return {"last": last, "median": med, "buckets": len(vals), "pct": top}


def marginal_series(sessions: list[SessionTokens], limit: int = 100) -> list:
    """跨额度周，按时间顺序返回每个完整 1% 区间消耗的 token。

    结果：[{"v": token, "w": 周标识}]，最多 limit 个；跨周点用 w 区分。
    """
    groups = _samples_by_window(sessions)
    out: list = []
    for key in sorted(groups):
        pts = _trajectory(groups[key])
        if len(pts) < 2:
            continue
        bottom = pts[0][1]
        top = pts[-1][1]
        k0 = int(math.ceil(bottom))
        k1 = int(math.floor(top)) - 1
        for k in range(k0, k1 + 1):
            v = _window_bucket(pts, k)
            if v > 0:
                out.append({"v": v, "w": key})
    return out[-limit:]


def fmt_tok(n: float) -> str:
    if n >= 1e8:
        return f"{n / 1e8:.2f}亿"
    if n >= 1e4:
        return f"{n / 1e4:.0f}万"
    return f"{int(n)}"
