"""夜间就寝时间决策：人格/日期/模型共同决定今晚几点睡（异常回退固定作息）。"""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ..shared.types import PersonaState

_ALLOWED_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or "Asia/Shanghai")
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def local_now(now: float | None, tz_name: str) -> datetime:
    return datetime.fromtimestamp(float(time.time() if now is None else now), _zone(tz_name))


def night_date(now: float | None, tz_name: str) -> str:
    """把 00:00–05:59 归属到前一个夜晚（跨年 00:30 仍算 12-31 的入睡计划）。"""
    dt = local_now(now, tz_name)
    if dt.hour < 6:
        dt = dt - timedelta(days=1)
    return dt.strftime("%Y-%m-%d")


def _minutes(value: str) -> int | None:
    match = _ALLOWED_RE.fullmatch(str(value or "").strip())
    if not match:
        return None
    return int(match.group(1)) * 60 + int(match.group(2))


def valid_bedtime(value: str) -> bool:
    return _minutes(value) is not None


def in_bedtime_range(value: str, earliest: str, latest: str) -> bool:
    minute = _minutes(value)
    low = _minutes(earliest)
    high = _minutes(latest)
    if minute is None or low is None or high is None:
        return False
    if low <= high:
        return low <= minute <= high
    return minute >= low or minute <= high


#: 农历春节（正月初一）公历日期；除夕 = 前一天。覆盖 2024–2040，过期后由模型/基础作息兜底。
_CNY_DATES: dict[int, str] = {
    2024: "02-10",
    2025: "01-29",
    2026: "02-17",
    2027: "02-06",
    2028: "01-26",
    2029: "02-13",
    2030: "02-03",
    2031: "01-23",
    2032: "02-11",
    2033: "01-31",
    2034: "02-19",
    2035: "02-08",
    2036: "01-28",
    2037: "02-15",
    2038: "02-04",
    2039: "01-24",
    2040: "02-12",
}


def _special_nights() -> dict[str, tuple[str, str]]:
    """完整夜晚归属日（YYYY-MM-DD，除夕按年查表）-> (bedtime, reason)。"""
    nights: dict[str, tuple[str, str]] = {}
    for year, md in _CNY_DATES.items():
        try:
            cny = datetime.strptime(f"{year}-{md}", "%Y-%m-%d")
        except ValueError:
            continue
        eve = (cny - timedelta(days=1)).strftime("%Y-%m-%d")
        nights[eve] = ("00:30", "除夕守岁，允许零点后入睡")
    return nights


def rule_bedtime(now: float | None, tz_name: str, base: str) -> tuple[str, str]:
    """无模型/模型失败时的保守规则：跨年夜、除夕允许过零点，其余沿用基础作息。"""
    nd = night_date(now, tz_name)
    if nd.endswith("-12-31"):
        return "00:30", "跨年夜，允许零点后入睡"
    special = _special_nights().get(nd)
    if special is not None:
        return special
    return base or "23:30", "按基础作息"


def build_prompt(
    *,
    now: float | None,
    tz_name: str,
    base_bedtime: str,
    earliest: str,
    latest: str,
    persona_key: str,
    state: PersonaState | None = None,
    native_persona_id: str = "",
    relationship: Any = None,
    memories: list[str] | None = None,
    allow_exception: bool = True,
) -> tuple[str, str]:
    dt = local_now(now, tz_name)
    traits = ""
    if state is not None:
        traits = ", ".join(f"{k}={float(v):.2f}" for k, v in (state.L or {}).items())
    rel = ""
    if relationship is not None:
        try:
            rel = f"亲密度 {float(getattr(relationship, 'intimacy', 0.5)):.2f}，张力 {float(getattr(relationship, 'tension', 0.0)):.2f}"
        except (TypeError, ValueError):
            rel = ""
    mem_lines = [str(m).strip()[:160] for m in (memories or []) if str(m).strip()][:8]
    memory_text = "\n".join(f"- {line}" for line in mem_lines) or "（无相关长期记忆）"
    exception_rule = (
        "普通日遵循基础作息，跨年/除夕/春节等重要节点可放宽；若长期记忆明确提到今晚是生日、旅行、考试后庆祝、跨年、"
        "约定熬夜等特殊日子，可以设 exception=true 并走出允许范围（仍是 HH:MM），但必须在 reason 里引用依据。"
        "不能仅凭模型猜测设置 exception；没有依据就遵守允许范围。"
        if allow_exception
        else "只能在允许范围内选择 HH:MM；不要设置 exception。"
    )
    system = (
        "你是夜间作息决策器。根据日期、星期、人格状态、关系与长期记忆，决定今晚开始睡觉的时间。"
        "可以结合常见历法/节日常识（跨年、除夕、春节等）判断；不要编造用户未说过的约定。"
        + exception_rule
        + "只输出一个 JSON 对象，不要 markdown："
        '{"bedtime":"HH:MM","reason":"简短中文理由","confidence":0.0,"exception":false}'
    )
    user = (
        f"本地日期：{dt.strftime('%Y-%m-%d %A')}，当前时间：{dt.strftime('%H:%M')}\n"
        f"基础就寝：{base_bedtime}；正常允许范围：{earliest}–{latest}\n"
        f"人格键：{persona_key}；原生人格可用：{bool(native_persona_id)}；状态倾向：{traits or '默认'}\n"
        f"关系：{rel or '普通'}\n"
        f"相关长期记忆：\n{memory_text}\n"
        "请给今晚的 bedtime。"
    )
    return system, user


def parse_decision(
    raw: str, *, earliest: str, latest: str, allow_exception: bool = True
) -> dict[str, Any] | None:
    text = str(raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    match = re.search(r"\{.*\}", text, flags=re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    bedtime = str(data.get("bedtime") or "").strip()
    reason = str(data.get("reason") or "")[:80]
    exception = bool(data.get("exception"))
    if allow_exception and exception and reason:
        # 特殊日子例外：允许走出正常范围，但必须是合法的 HH:MM。
        pass
    elif not valid_bedtime(bedtime) or not in_bedtime_range(bedtime, earliest, latest):
        return None
    if not valid_bedtime(bedtime):
        return None
    try:
        confidence = max(0.0, min(1.0, float(data.get("confidence", 0.5))))
    except (TypeError, ValueError):
        confidence = 0.5
    return {
        "bedtime": bedtime,
        "reason": reason,
        "confidence": confidence,
        "exception": bool(exception and allow_exception and reason),
    }


async def decide_with_model(
    provider: Any,
    *,
    now: float | None,
    tz_name: str,
    base_bedtime: str,
    earliest: str,
    latest: str,
    persona_key: str,
    state: PersonaState | None = None,
    native_persona_id: str = "",
    relationship: Any = None,
    memories: list[str] | None = None,
    allow_exception: bool = True,
    timeout_seconds: float = 8.0,
) -> dict[str, Any] | None:
    if provider is None:
        return None
    system, user = build_prompt(
        now=now,
        tz_name=tz_name,
        base_bedtime=base_bedtime,
        earliest=earliest,
        latest=latest,
        persona_key=persona_key,
        state=state,
        native_persona_id=native_persona_id,
        relationship=relationship,
        memories=memories,
        allow_exception=allow_exception,
    )
    try:
        response = await asyncio.wait_for(
            provider.text_chat(
                system_prompt=system,
                contexts=[{"role": "user", "content": user}],
                request_max_retries=1,
            ),
            timeout=max(2.0, float(timeout_seconds)),
        )
        raw = str(getattr(response, "completion_text", "") or "")
    except Exception:  # noqa: BLE001
        return None
    return parse_decision(
        raw,
        earliest=earliest,
        latest=latest,
        allow_exception=allow_exception,
    )
