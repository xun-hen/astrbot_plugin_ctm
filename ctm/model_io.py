"""共享的模型文本调用与 JSON 提取（纯标准库）。

只统一 I/O 与解析边界，不改变调用方的 prompt、JSON 字段或重试策略。
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.S | re.I)


def extract_json_object(
    text: Any, *, allow_fence: bool = False
) -> dict[str, Any] | None:
    """从模型输出中取出第一个 JSON 对象；失败返回 None。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    if allow_fence:
        match = _FENCE_RE.search(raw)
        if match:
            raw = match.group(1).strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(raw[start : end + 1])
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


async def call_text_chat(
    provider: Any,
    *,
    system_prompt: str,
    prompt: str,
    timeout_seconds: float,
) -> str | None:
    """单次调用 chat provider，超时/异常返回 None（重试由调用方决定）。"""
    if provider is None:
        return None
    try:
        response = await asyncio.wait_for(
            provider.text_chat(
                system_prompt=system_prompt,
                contexts=[{"role": "user", "content": prompt}],
                request_max_retries=1,
            ),
            timeout=max(1.0, float(timeout_seconds)),
        )
    except Exception:  # noqa: BLE001 - 模型失败由调用方降级
        return None
    return str(getattr(response, "completion_text", "") or "")
