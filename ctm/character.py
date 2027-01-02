"""角色状态层（M1）：`energy` / `mood` 两个慢变量 + 派生的 time_context。

设计约束（见 docs/ROADMAP.md §5）：

* **默认关闭**：`character.enabled=false` 时不建表读写、不注入、不写 `decision_json`，
  行为与 v0.8.x 逐字节一致。
* **纯函数、确定性**：`advance()` / `apply_turn()` 不读时钟以外的全局状态，
  测试用假时钟即可完全复现。
* **作用域按 persona**：主键 `persona_key = persona_id or "default"`，换会话不串状态。
* **time_context 不落库**：由「当前时间 + 上次交互时间」实时派生，跨天后自动正确。
* **不引入没有事件源的维度**（饥饿/健康）：模型会编造。
"""

from __future__ import annotations

import hashlib
import math
import time
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time as dtime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ..config import CharacterConfig

HOUR = 3600.0

#: 负情绪每轮压心情的幅度；正向情绪小幅回抬。未做成配置项，避免面板键膨胀。
NEGATIVE_MOOD_PENALTY = 0.04
POSITIVE_MOOD_BONUS = 0.02
#: 超过这个长度的一条消息算「长对话」，轻微消耗精力。
LONG_MESSAGE_CHARS = 400
LONG_MESSAGE_ENERGY_PENALTY = 0.01
#: 初始精力（不快不慢的中性值；mood 用配置里的基线）。
DEFAULT_ENERGY = 0.7

REASON_LIMIT = 3


def clamp01(value: float) -> float:
    """把数值夹到 0..1。"""
    return max(0.0, min(1.0, float(value)))


#: 情绪只有一个滑块：每轮最多移动一小步，当前状态由落点决定，不允许同时叠加多种情绪。
MOOD_MAX_DELTA_PER_TURN = 0.08
MOOD_STATE_CN = {
    "sad": "难过",
    "low": "低落",
    "calm": "平静",
    "relaxed": "轻松",
    "happy": "开心",
    "excited": "兴奋",
}
HEALTH_STATE_CN = {
    "healthy": "健康",
    "tired": "略疲惫",
    "uncomfortable": "不适",
    "sick": "生病",
    "weak": "虚弱",
}


def mood_state_of(value: float) -> str:
    """连续滑块 -> 当前唯一情绪标签（阈值按 0..1）。"""
    v = clamp01(value)
    if v < 0.20:
        return "sad"
    if v < 0.40:
        return "low"
    if v < 0.60:
        return "calm"
    if v < 0.80:
        return "relaxed"
    if v < 0.95:
        return "happy"
    return "excited"


def health_state_of(value: float) -> str:
    """健康滑块 -> 状况标签；健康与心情分开。"""
    v = clamp01(value)
    if v >= 0.85:
        return "healthy"
    if v >= 0.65:
        return "tired"
    if v >= 0.45:
        return "uncomfortable"
    if v >= 0.25:
        return "sick"
    return "weak"


#: 角色健康只由角色自己的睡眠/精力/角色事件演进，不用用户消息里的症状关键词。
#: 长期精力透支会降低免疫力，并按 persona+日期做一次确定性的“可能生病”判定；
#: 判定结果只取决于角色状态，测试可用固定 persona_key/时间复现。

#: 白天休息/小憩信号：命中后开一个 rest window，后续 advance 按休息速率恢复精力。
_REST_PATTERNS = (
    "午休", "午睡", "小憩", "眯一会", "眯一会儿", "打个盹", "打盹",
    "补觉", "补个觉", "回血", "闭目养神",
    "我去休息", "我先休息", "去休息了", "休息一下", "休息一会", "休息一会儿",
    "歇一会", "歇一会儿", "躺一会", "躺一会儿", "睡一会", "睡一会儿",
)


def looks_like_rest(text: str) -> bool:
    raw = str(text or "")
    return any(word in raw for word in _REST_PATTERNS)


@dataclass(frozen=True)
class CharacterState:
    """一个 persona 的角色状态快照（不可变）。

    `mood` 是唯一的情绪滑块（0..1），`mood_state` 是由滑块落点派生的“当前这一种”情绪；
    每轮只允许情绪滑块移动一小步（滑动变阻器），不同时叠加多种情绪。
    `health` 是独立于情绪的健康状况（受伤/生病/不适 ≠ 心情差）。
    """

    persona_key: str
    energy: float = DEFAULT_ENERGY
    mood: float = 0.55
    updated_at: float = 0.0
    reasons: tuple[str, ...] = ()
    extra: dict[str, float] = field(default_factory=dict)
    mood_state: str = "calm"
    health: float = 1.0
    health_state: str = "healthy"

    def to_dict(self) -> dict[str, Any]:
        """导出为可 JSON 序列化的字典（含派生情绪/健康状态）。"""
        return {
            "persona_key": self.persona_key,
            "energy": round(self.energy, 4),
            "mood": round(self.mood, 4),
            "mood_state": self.mood_state,
            "health": round(self.health, 4),
            "health_state": self.health_state,
            "updated_at": self.updated_at,
            "reasons": list(self.reasons),
            "extra": dict(self.extra),
        }


def initial(
    persona_key: str, now: float, cfg: CharacterConfig
) -> CharacterState:
    """新建一个 persona 的初始状态。"""
    mood = clamp01(cfg.mood_baseline)
    return CharacterState(
        persona_key=persona_key,
        energy=DEFAULT_ENERGY,
        mood=mood,
        updated_at=float(now),
        reasons=("初始化",),
        mood_state=mood_state_of(mood),
        health=1.0,
        health_state="healthy",
    )


# --------------------------------------------------------------------------- 时间口径
def local_tz(name: str):
    """解析时区名；非法或缺少 tzdata 时退回 UTC（不抛异常）。"""
    try:
        return ZoneInfo(name or "UTC")
    except Exception:  # noqa: BLE001 - 时区不影响主链路
        return ZoneInfo("UTC")


def _parse_hhmm(text: str, default: str) -> int:
    """把 `HH:MM` 解析成当天分钟数；非法回退默认值。"""
    from .timeutil import parse_hhmm

    for candidate in (text, default):
        parsed = parse_hhmm(candidate)
        if parsed is not None:
            return parsed
    return 0

def sleep_window(cfg: CharacterConfig) -> tuple[int, int]:
    """返回睡眠窗口（当天分钟数，可能是跨天窗口）。"""
    return (
        _parse_hhmm(cfg.sleep_start, "23:30"),
        _parse_hhmm(cfg.sleep_end, "07:00"),
    )


def is_sleep_time(ts: float, cfg: CharacterConfig, tz: Any = None) -> bool:
    """判断某个时刻是否落在睡眠窗口内（支持跨天）。"""
    zone = tz or local_tz(cfg.timezone)
    local = datetime.fromtimestamp(float(ts), zone)
    minute = local.hour * 60 + local.minute
    start, end = sleep_window(cfg)
    if start == end:
        return False
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def _window_overlap_hours(
    start_ts: float,
    end_ts: float,
    sleep_start: int,
    sleep_end: int,
    zone: Any,
) -> float:
    """统计 `[start_ts, end_ts)` 与某个每日窗口（当天分钟数）的重叠小时数。"""
    if end_ts <= start_ts or sleep_start == sleep_end:
        return 0.0
    begin = datetime.fromtimestamp(float(start_ts), zone)
    finish = datetime.fromtimestamp(float(end_ts), zone)
    total = 0.0
    day: date = begin.date()
    # 上限兜底：正常调用间隔只有小时级，这里防病态时间戳（如时钟回拨到 1970）。
    for _ in range(400):
        if day > finish.date():
            break
        window_start = datetime.combine(
            day, dtime(sleep_start // 60, sleep_start % 60), tzinfo=zone
        )
        if sleep_start < sleep_end:
            window_end = datetime.combine(
                day, dtime(sleep_end // 60, sleep_end % 60), tzinfo=zone
            )
        else:
            window_end = datetime.combine(
                day + timedelta(days=1),
                dtime(sleep_end // 60, sleep_end % 60),
                tzinfo=zone,
            )
        overlap_start = max(begin, window_start)
        overlap_end = min(finish, window_end)
        if overlap_end > overlap_start:
            total += (overlap_end - overlap_start).total_seconds() / HOUR
        day += timedelta(days=1)
    return total


def sleep_overlap_hours(
    start_ts: float, end_ts: float, cfg: CharacterConfig, tz: Any = None
) -> float:
    """统计与核心睡眠窗口的重叠小时数（确定性、跨天正确）。"""
    zone = tz or local_tz(cfg.timezone)
    sleep_start, sleep_end = sleep_window(cfg)
    return _window_overlap_hours(start_ts, end_ts, sleep_start, sleep_end, zone)


def fuzzy_sleep_hours(
    start_ts: float, end_ts: float, cfg: CharacterConfig, tz: Any = None
) -> float:
    """按「大致作息」折中计算睡眠小时数。

    作息不固定时，入睡/起床会前后浮动。核心窗口按 100% 计睡眠；
    核心窗口前后各 `sleep_fuzz_minutes` 分钟按 50% 计睡眠，
    既不会因为晚睡半小时就完全不恢复，也不会把清醒时间当成熟睡。
    """
    zone = tz or local_tz(cfg.timezone)
    sleep_start, sleep_end = sleep_window(cfg)
    core = _window_overlap_hours(start_ts, end_ts, sleep_start, sleep_end, zone)
    fuzz = max(0, min(240, int(getattr(cfg, "sleep_fuzz_minutes", 0) or 0)))
    if fuzz <= 0 or sleep_start == sleep_end:
        return core
    expanded_start = (sleep_start - fuzz) % 1440
    expanded_end = (sleep_end + fuzz) % 1440
    expanded = _window_overlap_hours(
        start_ts, end_ts, expanded_start, expanded_end, zone
    )
    return core + max(0.0, expanded - core) * 0.5


# --------------------------------------------------------------------------- 演进
def advance(
    state: CharacterState, now: float, cfg: CharacterConfig, *, tz: Any = None
) -> CharacterState:
    """按经过时间衰减精力、恢复睡眠、把心情拉回基线。

    纯函数：`now <= state.updated_at` 时原样返回（时钟回拨不产生负演进）。
    """
    now = float(now)
    if now <= state.updated_at:
        return state
    zone = tz or local_tz(cfg.timezone)
    total_hours = (now - state.updated_at) / HOUR
    sleep_hours = min(total_hours, fuzzy_sleep_hours(state.updated_at, now, cfg, zone))
    awake_hours = max(0.0, total_hours - sleep_hours)
    extra = dict(state.extra)
    rest_awake = 0.0
    try:
        rest_start = float(extra.get("_rest_start") or 0.0)
        rest_until = float(extra.get("_rest_until") or 0.0)
    except (TypeError, ValueError):
        rest_start = rest_until = 0.0
    if rest_start > 0 and rest_until > rest_start:
        seg_start = max(state.updated_at, rest_start)
        seg_end = min(now, rest_until)
        if seg_end > seg_start:
            rest_total = (seg_end - seg_start) / HOUR
            sleep_in_rest = fuzzy_sleep_hours(seg_start, seg_end, cfg, zone)
            rest_awake = max(0.0, min(rest_total, rest_total - sleep_in_rest))
        if now >= rest_until:
            extra.pop("_rest_start", None)
            extra.pop("_rest_until", None)
    idle_after = max(0.0, float(getattr(cfg, "rest_idle_after_hours", 0.0) or 0.0))
    if rest_awake <= 0.0 and idle_after > 0.0 and awake_hours > idle_after:
        # 白天完全没有消息时，把超过阈值的部分按“空闲休息”恢复（不要求用户先说午休）。
        rest_awake = awake_hours - idle_after
    rest_awake = min(rest_awake, awake_hours)
    active_awake = max(0.0, awake_hours - rest_awake)
    energy = state.energy
    energy -= cfg.energy_decay_per_hour * active_awake
    energy += cfg.energy_sleep_recover_per_hour * sleep_hours
    energy += getattr(cfg, "rest_recover_per_hour", 0.12) * rest_awake
    mood = cfg.mood_baseline + (state.mood - cfg.mood_baseline) * math.exp(
        -cfg.mood_regress_per_hour * total_hours
    )
    reasons = list(state.reasons)
    if sleep_hours >= 0.5:
        reasons.append(f"睡眠恢复 +{energy_delta_text(cfg.energy_sleep_recover_per_hour * sleep_hours)}")
    if rest_awake >= 0.25:
        reasons.append(
            f"休息恢复 +{energy_delta_text(getattr(cfg, 'rest_recover_per_hour', 0.12) * rest_awake)}"
        )
    if sleep_hours < 0.5 and rest_awake < 0.25 and awake_hours >= 0.5:
        reasons.append(f"清醒衰减 -{energy_delta_text(cfg.energy_decay_per_hour * awake_hours)}")
    # 角色自己的健康：睡眠恢复、睡眠不足/精力透支消耗；与用户消息内容无关。
    health = float(state.health)
    if sleep_hours >= 3.0:
        health += min(0.08, (sleep_hours - 3.0) * 0.02)
    if total_hours >= 3.0 and sleep_hours < 4.0:
        health -= (4.0 - sleep_hours) * 0.01
    if energy < 0.25 and awake_hours >= 0.5:
        health -= min(0.03, awake_hours * 0.005)
    health = clamp01(health)
    return replace(
        state,
        energy=clamp01(energy),
        mood=clamp01(mood),
        mood_state=mood_state_of(mood),
        health=health,
        health_state=health_state_of(health),
        updated_at=now,
        reasons=tuple(reasons[-REASON_LIMIT:]),
        extra=extra,
    )


def energy_delta_text(delta: float) -> str:
    """把精力变化量格式化成两位小数。"""
    return f"{abs(float(delta)):.2f}"


def apply_turn(
    state: CharacterState,
    signal: Any,
    decision: Any,
    cfg: CharacterConfig,
    *,
    now: float | None = None,
    tz: Any = None,
) -> CharacterState:
    """一轮消息带来的小幅演进：深夜扣精力、负情绪压心情、长消息轻微降精力。

    只改 `energy` / `mood` / `updated_at` / `reasons`；clamp 到 0..1。
    """
    now = float(time.time() if now is None else now)
    zone = tz or local_tz(cfg.timezone)
    energy = state.energy
    mood = state.mood
    reasons = list(state.reasons)

    if is_sleep_time(now, cfg, zone):
        energy -= cfg.late_night_energy_penalty
        reasons.append(f"深夜 -{energy_delta_text(cfg.late_night_energy_penalty)}")

    try:
        score = float(getattr(signal, "emotion_score", 0.0) or 0.0)
    except (TypeError, ValueError):
        score = 0.0
    mood_delta = 0.0
    if score < 0:
        mood_delta = -NEGATIVE_MOOD_PENALTY * abs(score)
        reasons.append("负面情绪")
    elif score > 0:
        mood_delta = POSITIVE_MOOD_BONUS * score
        reasons.append("正向情绪")
    # 情绪只有一个滑块：每轮只向一个方向移动一小步，不能同轮叠加多种情绪。
    mood += max(-MOOD_MAX_DELTA_PER_TURN, min(MOOD_MAX_DELTA_PER_TURN, mood_delta))

    text = str(getattr(signal, "text", "") or "")
    if len(text) >= LONG_MESSAGE_CHARS:
        energy -= LONG_MESSAGE_ENERGY_PENALTY
        reasons.append("长消息")

    # 角色自己的健康：精力长期透支 -> 免疫力下降，按 persona+日期确定性“可能生病”。
    health = clamp01(float(state.health))
    extra = dict(state.extra)
    if looks_like_rest(text):
        minutes = max(1, int(getattr(cfg, "rest_duration_minutes", 45) or 45))
        extra["_rest_start"] = float(now)
        extra["_rest_until"] = float(now + minutes * 60)
        reasons.append("开始休息")
    if energy < 0.30:
        health = clamp01(health - 0.005)
        reasons.append("精力透支")
        day = int(now // 86400)
        if extra.get("_sick_day") != float(day):
            seed = hashlib.sha1(f"{state.persona_key}:{day}".encode("utf-8")).hexdigest()
            chance = 0.12 if energy < 0.20 else 0.06
            if int(seed[:4], 16) / 65535.0 < chance:
                health = clamp01(health - 0.15)
                reasons.append("着凉生病")
            extra["_sick_day"] = float(day)

    return replace(
        state,
        energy=clamp01(energy),
        mood=clamp01(mood),
        mood_state=mood_state_of(mood),
        health=health,
        health_state=health_state_of(health),
        updated_at=now,
        reasons=tuple(reasons[-REASON_LIMIT:]),
        extra=extra,
    )


# --------------------------------------------------------------------------- 派生与渲染
def time_context(now: float, last_interaction_at: float, cfg: CharacterConfig,
                 *, tz: Any = None) -> str:
    """派生「现在是什么时段、距上次交互多久」（不落库）。"""
    zone = tz or local_tz(cfg.timezone)
    local = datetime.fromtimestamp(float(now), zone)
    hour = local.hour
    if 5 <= hour < 7:
        label = "清晨"
    elif 7 <= hour < 11:
        label = "上午"
    elif 11 <= hour < 14:
        label = "午休"
    elif 14 <= hour < 18:
        label = "下午"
    elif 18 <= hour < 22:
        label = "晚上"
    else:
        label = "深夜"
    gap = max(0.0, float(now) - float(last_interaction_at or now))
    if gap < 300:
        gap_text = "刚聊过"
    elif gap >= 72 * HOUR:
        gap_text = "好久没聊"
    elif gap >= 24 * HOUR:
        gap_text = "隔了一天多"
    else:
        gap_text = f"距上次约 {int(gap // HOUR)} 小时"
    return f"{label}，{gap_text}"


def energy_level(value: float) -> str:
    """精力档位（注入文案用）。"""
    if value >= 0.75:
        return "充沛"
    if value >= 0.55:
        return "正常"
    if value >= 0.4:
        return "偏低"
    return "很低"


def mood_level(value: float) -> str:
    """心情档位（注入文案用）。"""
    if value >= 0.65:
        return "不错"
    if value >= 0.5:
        return "平稳"
    if value >= 0.35:
        return "有点低"
    return "低落"


def format_segment(
    state: CharacterState,
    now: float,
    cfg: CharacterConfig,
    *,
    last_interaction_at: float | None = None,
    tz: Any = None,
) -> str:
    """渲染「角色此刻」注入段（≤ `max_inject_chars`）。"""
    context = time_context(
        now,
        state.updated_at if last_interaction_at is None else last_interaction_at,
        cfg,
        tz=tz,
    )
    mood_cn = MOOD_STATE_CN.get(state.mood_state, mood_level(state.mood))
    health_cn = HEALTH_STATE_CN.get(state.health_state, "健康")
    text = (
        f"角色此刻：精力{energy_level(state.energy)}（{state.energy:.2f}），"
        f"心情{mood_cn}（{state.mood:.2f}），健康{health_cn}；现在是{context}。"
    )
    limit = max(10, int(cfg.max_inject_chars))
    if len(text) > limit:
        text = text[:limit]
    return text


def segment_tokens(text: str) -> int:
    """与注入预算同一口径（每 4 字符 1 token）。"""
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 4))
