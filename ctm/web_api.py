"""插件可视化页面的后端（只读）。

页面通过 AstrBot 的插件页面 bridge 调这些接口：`/{plugin}/overview` 等。
所有接口**只读**，不接受任何写操作；查询参数做 clamp，非法类型返回 400。

页面不可用时（老版本没有 `astrbot.api.web`）整个模块降级，不影响插件主流程。
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from astrbot.api import logger

from ..config import PLUGIN_NAME
from . import capabilities, registry, selfcheck
from . import character as character_mod
from . import strategies
from .auth import AuthError
from .overrides import VALID_ACTIONS
from .params import as_id, parse_int_in_range

try:  # 老版本没有页面 API 时整体降级
    from astrbot.api.web import error_response, json_response, request

    WEB_API_AVAILABLE = True
except Exception:  # noqa: BLE001
    error_response = None  # type: ignore[assignment]
    json_response = None  # type: ignore[assignment]
    request = None  # type: ignore[assignment]
    WEB_API_AVAILABLE = False

MAX_LIMIT = 200
DEFAULT_LIMIT = 50

AUTH_COOKIE = "ctm_session"
AUTH_COOKIE_MAX_AGE = 30 * 86400


def _auth_cookie(token: str) -> str:
    """会话 Cookie：HttpOnly + SameSite=Lax；HTTP 面板下不加 Secure。"""
    return (
        f"{AUTH_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; "
        f"Max-Age={AUTH_COOKIE_MAX_AGE}"
    )


def _clear_auth_cookie() -> str:
    return f"{AUTH_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"


def _auth_status_code(code: str) -> int:
    if code == "invalid_credentials":
        return 401
    if code == "already_registered":
        return 409
    if code == "too_many_attempts":
        return 429
    if code == "store_error":
        return 500
    return 400


def parse_limit(raw: Any) -> int:
    """解析并夹紧 limit；非整数抛 ValueError（前端 bug 不静默）。"""
    return parse_int_in_range(
        raw,
        default=DEFAULT_LIMIT,
        low=1,
        high=MAX_LIMIT,
        strict=True,
        error_message="limit must be an integer",
    )

def _decode_decision(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def _read_body() -> dict[str, Any]:
    """读取 POST body（JSON）；失败返回空 dict，不抛异常。"""
    try:
        data = await request.json({})
    except Exception:  # noqa: BLE001 - body 非法按空处理
        return {}
    return data if isinstance(data, dict) else {}


def _as_id(value: Any) -> str:
    """把 body 里的 id 归一化成非空字符串；非法返回空串。"""
    return as_id(value)


class PageApi:
    """页面只读视图。

    路由只在插件第一次加载时注册一次，而 AstrBot 重载会创建**新实例**；
    若这里钉死旧实例，重载后页面/自检会一直显示旧状态（真机踩过：
    新实例建库失败，但页面读的是旧实例，看起来"没变化"）。
    所以这里每次请求都通过 `provider` 解析当前实例。
    """

    def __init__(self, plugin: Any, provider: Any = None) -> None:
        """初始化。

        Args:
            plugin: 兜底插件实例。
            provider: 无参回调，返回当前活跃实例（可为 None）。
        """
        self._fallback = plugin
        self._provider = provider

    @property
    def plugin(self) -> Any:
        """解析当前活跃实例；解析失败时退回注册时的实例。"""
        if self._provider is not None:
            try:
                current = self._provider()
            except Exception:  # noqa: BLE001
                current = None
            if current is not None:
                return current
        return self._fallback

    async def api_overview(self) -> Any:
        """概览：生效配置、诊断计数、表计数、聚合/长期记忆状态。"""
        plugin = self.plugin
        cfg = plugin.cfg
        diag = plugin.diag.as_dict()
        lt_enabled = plugin.lt is not None
        lt_items = plugin.lt.stats()["items"] if lt_enabled else 0
        return json_response(
            {
                "enabled": cfg.enabled,
                "topic": {
                    "mode": cfg.topic.mode,
                    "auto_threshold": cfg.topic.auto_threshold,
                    "debug_mode": cfg.topic.debug_mode,
                    "new_conversation_notice": cfg.topic.new_conversation_notice,
                    "strategy": cfg.topic.auto_switch_strategy,
                    "threshold": cfg.topic.topic_threshold,
                    "min_turns": cfg.topic.min_turns_before_switch,
                    "cooldown_seconds": cfg.topic.switch_cooldown_seconds,
                    "judge_enabled": cfg.topic.judge_enabled,
                    "judge_provider_id": cfg.topic.judge_provider_id or "（当前会话模型）",
                    "judge_min_confidence": cfg.topic.judge_min_confidence,
                    "judge_max_checks_per_hour": cfg.topic.judge_max_checks_per_hour,
                    "detect_in_hook": cfg.topic.detect_in_hook_enabled,
                },
                "aggregation": {
                    "enabled": cfg.topic.aggregation_enabled,
                    "debounce_seconds": cfg.topic.aggregation_debounce_seconds,
                    "max_wait_seconds": cfg.topic.aggregation_max_wait_seconds,
                    "adaptive": cfg.topic.aggregation_adaptive_enabled,
                    "adaptive_min": cfg.topic.aggregation_adaptive_min_seconds,
                    "adaptive_max": cfg.topic.aggregation_adaptive_max_seconds,
                    "active": plugin.aggregation.active_rounds(),
                    "windows": plugin.aggregation.adaptive_stats(),
                    "media_window_seconds": (
                        cfg.topic.aggregation_media_window_seconds
                    ),
                    "followers": int(
                        getattr(plugin.diag, "aggregation_followers", 0) or 0
                    ),
                },
                "budget": {
                    "injection_tokens": cfg.memory.injection_budget_tokens,
                    "summary_limit": cfg.memory.summary_limit,
                    "assertion_limit": cfg.memory.assertion_limit,
                    "episode_limit": cfg.memory.episode_limit,
                    "max_prompt_growth_ratio": cfg.injection.max_prompt_growth_ratio,
                },
                "longterm": {
                    "enabled": lt_enabled,
                    "items": lt_items,
                },
                "character": self._character_overview(plugin),
                "proactive": self._proactive_overview(plugin),
                "diag": diag,
                "tables": plugin.store.stats(),
                "db": plugin.store.health(),
                "selfcheck": selfcheck.run(plugin),
                "extensions": registry.registered_counts(),
            }
        )

    def _character_overview(self, plugin: Any) -> dict[str, Any]:
        """概览用：角色状态开关与 persona 数。"""
        if not plugin.cfg.character.enabled:
            return {"enabled": False, "personas": 0}
        try:
            return {"enabled": True, "personas": len(plugin.store.list_characters())}
        except Exception:  # noqa: BLE001
            return {"enabled": True, "personas": 0}

    def _proactive_overview(self, plugin: Any) -> dict[str, Any]:
        """概览用：主动行为开关与待处理意图数。"""
        if not plugin.proactive_available:
            return {"enabled": False, "pending": 0}
        try:
            pending = len(
                plugin.store.list_proactive_intents(
                    limit=200, statuses=("pending",)
                )
            )
        except Exception:  # noqa: BLE001
            pending = 0
        try:
            from .integrations.qzone import qzone_available

            qzone_on = qzone_available()
        except Exception:  # noqa: BLE001
            qzone_on = False
        try:
            qzone_next_at = float(plugin.store.get_meta("qzone:next_post_at", 0.0) or 0.0)
            qzone_next_reply_at = float(plugin.store.get_meta("qzone:next_reply_at", 0.0) or 0.0)
        except Exception:  # noqa: BLE001
            qzone_next_at = 0.0
            qzone_next_reply_at = 0.0
        return {
            "enabled": True,
            "pending": pending,
            "qzone_available": bool(qzone_on),
            "qzone_next_at": qzone_next_at,
            "qzone_reply_enabled": bool(getattr(plugin.cfg.proactive, "qzone_reply_enabled", True)),
            "qzone_next_reply_at": qzone_next_reply_at,
            "last_scan": getattr(plugin, "_last_proactive_summary", {}) or {},
        }

    async def api_turns(self) -> Any:
        """最近决策日志（不含记忆正文）。"""
        try:
            limit = parse_limit(request.query.get("limit"))
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        rows = []
        for row in self.plugin.store.recent_turn_logs(limit):
            decision = _decode_decision(row.get("decision_json"))
            rows.append(
                {
                    "turn_id": str(row.get("turn_id", ""))[:12],
                    "session": str(row.get("session_id", "")),
                    "action": decision.get("topic_action", ""),
                    "persona": decision.get("persona_mode", ""),
                    "tokens": int(row.get("injected_tokens") or 0),
                    "dropped": len(decision.get("dropped_items") or []),
                    "at": float(row.get("created_at") or 0),
                }
            )
        return json_response({"items": rows})

    async def api_topics(self) -> Any:
        """最近话题。"""
        try:
            limit = parse_limit(request.query.get("limit"))
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        rows = [
            {
                "id": row.get("id"),
                "session": str(row.get("session_id", "")),
                "title": str(row.get("title", "")),
                "status": str(row.get("status", "")),
                "summary": str(row.get("summary") or "")[:120],
                "at": float(row.get("last_active_at") or 0),
            }
            for row in self.plugin.store.recent_topics(limit)
        ]
        return json_response({"items": rows})

    async def api_memories(self) -> Any:
        """最近长期记忆。"""
        if self.plugin.lt is None:
            return json_response({"items": [], "enabled": False})
        try:
            limit = parse_limit(request.query.get("limit"))
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        rows = [
            {
                "id": str(row.get("id", "")),
                "id_short": str(row.get("id", ""))[:8],
                "scope": f"{row.get('scope_type')}:{row.get('scope_id')}",
                "kind": str(row.get("kind", "")),
                "slot_key": str(row.get("slot_key") or ""),
                "content": str(row.get("content") or "")[:200],
                "importance": round(float(row.get("importance") or 0), 2),
                "confidence": round(float(row.get("confidence") or 0), 2),
                "status": str(row.get("status") or ""),
                "at": float(row.get("updated_at") or 0),
                "expires_at": row.get("expires_at"),
                "ttl_kind": str(row.get("ttl_kind") or row.get("kind") or ""),
                "use_count": int(row.get("use_count") or 0),
                "last_used_at": row.get("last_used_at"),
                "archived_at": row.get("archived_at"),
                "superseded_by": str(row.get("superseded_by") or ""),
            }
            for row in self.plugin.lt.store.recent_items(
                limit,
                statuses=("active", "candidate", "archived", "dormant", "superseded", "stale"),
            )
        ]
        return json_response({"items": rows, "enabled": True})

    async def api_memory_detail(self) -> Any:
        """长期记忆详情：状态/TTL/使用次数/来源证据。"""
        if self.plugin.lt is None:
            return error_response("longterm disabled", status_code=400)
        item_id = str(request.query.get("id") or "").strip()
        if not item_id:
            return error_response("id required", status_code=400)
        row = self.plugin.lt.store.get(item_id)
        if row is None:
            return error_response("not found", status_code=404)
        out = dict(row)
        out["evidence"] = self.plugin.lt.store.list_evidence(item_id)
        out["evidence_count"] = int(row.get("evidence_count") or 0)
        return json_response({"item": out})

    async def api_memory_trace(self) -> Any:
        """最近召回追踪 + 状态统计 + 作用域列表（管理页解释为什么召回/没召回）。"""
        if self.plugin.lt is None:
            return error_response("longterm disabled", status_code=400)
        return json_response(
            {
                "last_recall": self.plugin.lt.last_recall or {},
                "statuses": self.plugin.lt.store.counts_by_status(),
                "scopes": self.plugin.lt.store.list_scopes(100),
                "lifecycle": {
                    "ttl_event_days": self.plugin.lt.cfg.ttl_event_days,
                    "ttl_task_days": self.plugin.lt.cfg.ttl_task_days,
                    "ttl_preference_days": self.plugin.lt.cfg.ttl_preference_days,
                    "ttl_fact_days": self.plugin.lt.cfg.ttl_fact_days,
                    "ttl_profile_days": self.plugin.lt.cfg.ttl_profile_days,
                },
            }
        )

    async def api_memory_recall_test(self) -> Any:
        """召回测试：按 query + scope 查看候选/入选/丢弃（不写入、不 touch）。"""
        if self.plugin.lt is None:
            return error_response("longterm disabled", status_code=400)
        query = str(request.query.get("query") or request.query.get("q") or "").strip()
        if not query:
            return error_response("query required", status_code=400)
        scope_raw = str(request.query.get("scope") or "user:shared:me").strip()
        scope_type, _, ident = scope_raw.partition(":")
        if scope_type not in ("user", "group") or not ident:
            return error_response("scope must be user:<platform>:<id> or group:<platform>:<group>", status_code=400)
        platform_id, _, target = ident.partition(":")
        try:
            result = self.plugin.lt.recall_probe(
                platform_id=platform_id,
                sender_id=target if scope_type == "user" else "",
                group_id=target if scope_type == "group" else "",
                is_group=scope_type == "group",
                query=query,
                limit=20,
            )
        except Exception as exc:  # noqa: BLE001
            return error_response(f"recall test failed: {exc}", status_code=500)
        result["scope"] = scope_raw
        return json_response(result)

    # ------------------------------------------------------------------ 写操作
    async def api_longterm_archive(self) -> Any:
        """归档一条长期记忆（保留可恢复）。"""
        if self.plugin.lt is None:
            return error_response("longterm disabled", status_code=400)
        body = await _read_body()
        item_id = _as_id(body.get("id"))
        if not item_id:
            return error_response("id required", status_code=400)
        try:
            done = self.plugin.lt.store.archive(item_id, reason="page")
        except Exception as exc:  # noqa: BLE001
            return error_response(f"archive failed: {exc}", status_code=500)
        return json_response({"archived": bool(done)})

    async def api_longterm_restore(self) -> Any:
        """恢复 archived/dormant/stale/superseded 记忆并清空 TTL。"""
        if self.plugin.lt is None:
            return error_response("longterm disabled", status_code=400)
        body = await _read_body()
        item_id = _as_id(body.get("id"))
        if not item_id:
            return error_response("id required", status_code=400)
        try:
            done = self.plugin.lt.store.restore(item_id)
        except Exception as exc:  # noqa: BLE001
            return error_response(f"restore failed: {exc}", status_code=500)
        return json_response({"restored": bool(done)})

    async def api_longterm_edit(self) -> Any:
        """编辑长期记忆正文/重要度（重新计算 dedupe_hash；下一轮召回生效）。"""
        if self.plugin.lt is None:
            return error_response("longterm disabled", status_code=400)
        body = await _read_body()
        item_id = _as_id(body.get("id"))
        if not item_id:
            return error_response("id required", status_code=400)
        row = self.plugin.lt.store.get(item_id)
        if row is None:
            return error_response("not found", status_code=404)
        content = str(body.get("content") or row.get("content") or "").strip()
        if not content:
            return error_response("content required", status_code=400)
        try:
            from .longterm.manager import _dedupe_hash

            updates: dict[str, Any] = {"content": content}
            if "importance" in body:
                try:
                    updates["importance"] = max(0.0, min(1.0, float(body["importance"])))
                except (TypeError, ValueError):
                    pass
            updates["dedupe_hash"] = _dedupe_hash(
                str(row.get("scope_type") or ""),
                str(row.get("scope_id") or ""),
                str(row.get("kind") or "fact"),
                str(row.get("slot_key") or ""),
                content,
            )
            self.plugin.lt.store.update(item_id, **updates)
            self.plugin.lt.store.audit(
                memory_id=item_id, action="edit", actor="page",
                detail=json.dumps({"content": content}, ensure_ascii=False),
            )
        except Exception as exc:  # noqa: BLE001
            return error_response(f"edit failed: {exc}", status_code=500)
        return json_response({"updated": True})

    async def api_longterm_delete(self) -> Any:
        """删除一条长期记忆（写操作）。"""
        if self.plugin.lt is None:
            return error_response("longterm disabled", status_code=400)
        body = await _read_body()
        item_id = _as_id(body.get("id"))
        if not item_id:
            return error_response("id required", status_code=400)
        try:
            deleted = self.plugin.lt.store.delete(item_id)
            self.plugin.lt.store.audit(
                memory_id=item_id, action="forget", actor="page"
            )
        except Exception as exc:  # noqa: BLE001
            return error_response(f"delete failed: {exc}", status_code=500)
        return json_response({"deleted": bool(deleted)})

    async def api_longterm_stale(self) -> Any:
        """把一条长期记忆标为 stale（不再注入，写操作）。"""
        if self.plugin.lt is None:
            return error_response("longterm disabled", status_code=400)
        body = await _read_body()
        item_id = _as_id(body.get("id"))
        if not item_id:
            return error_response("id required", status_code=400)
        try:
            row = self.plugin.lt.store.get(item_id)
            if row is None:
                return error_response("not found", status_code=404)
            self.plugin.lt.store.set_status(item_id, "stale")
            self.plugin.lt.store.audit(
                memory_id=item_id,
                scope_type=str(row.get("scope_type") or ""),
                scope_id=str(row.get("scope_id") or ""),
                action="stale",
                actor="page",
            )
        except Exception as exc:  # noqa: BLE001
            return error_response(f"stale failed: {exc}", status_code=500)
        return json_response({"status": "stale"})

    async def api_memory_delete(self) -> Any:
        """删除一条短期记忆（写操作）。"""
        body = await _read_body()
        try:
            memory_id = int(_as_id(body.get("id")))
        except (TypeError, ValueError):
            return error_response("id must be an integer", status_code=400)
        try:
            deleted = self.plugin.store.delete_memory(memory_id)
        except Exception as exc:  # noqa: BLE001
            return error_response(f"delete failed: {exc}", status_code=500)
        return json_response({"deleted": bool(deleted)})

    async def api_memory_edit(self) -> Any:
        """修正一条短期记忆正文（写操作，降权 + 记录 corrected_count）。"""
        body = await _read_body()
        try:
            memory_id = int(_as_id(body.get("id")))
        except (TypeError, ValueError):
            return error_response("id must be an integer", status_code=400)
        content = str(body.get("content") or "").strip()
        if not content:
            return error_response("content required", status_code=400)
        try:
            self.plugin.store.mark_corrected(memory_id)
            self.plugin.store.update_memory_content(memory_id, content)
        except Exception as exc:  # noqa: BLE001
            return error_response(f"edit failed: {exc}", status_code=500)
        return json_response({"updated": True})

    async def api_character(self) -> Any:
        """角色状态（M1）：全部 persona 的精力/心情/时段。"""
        plugin = self.plugin
        cfg = plugin.cfg.character
        if not cfg.enabled:
            return json_response({"items": [], "enabled": False})
        now = time.time()
        items = []
        try:
            rows = plugin.store.list_characters()
        except Exception as exc:  # noqa: BLE001
            return error_response(f"character read failed: {exc}", status_code=500)
        for row in rows:
            updated_at = float(row.get("updated_at") or 0.0)
            persona_key = str(row.get("persona_key") or "default")
            mood = float(row.get("mood") or 0.0)
            try:
                detail = plugin.store.load_character(persona_key) or {}
                extra = detail.get("extra") if isinstance(detail.get("extra"), dict) else {}
                health = max(0.0, min(1.0, float(extra.get("_health", 1.0))))
            except Exception:  # noqa: BLE001
                health = 1.0
            items.append(
                {
                    "persona_key": persona_key,
                    "energy": round(float(row.get("energy") or 0.0), 3),
                    "mood": round(mood, 3),
                    "mood_state": character_mod.mood_state_of(mood),
                    "health": round(health, 3),
                    "health_state": character_mod.health_state_of(health),
                    "time_context": character_mod.time_context(
                        now, updated_at, cfg
                    ),
                    "reasons": list(row.get("reasons") or []),
                    "updated_at": updated_at,
                }
            )
        return json_response({"items": items, "enabled": True})

    async def api_capabilities(self) -> Any:
        """M6：最近一条消息的平台能力快照 + 文档矩阵（只读）。"""
        last = getattr(self.plugin, "last_capabilities", None)
        return json_response(
            {
                "last": last.to_dict() if last is not None else None,
                "matrix": capabilities.matrix(),
            }
        )

    async def api_character_history(self) -> Any:
        """角色状态历史（24h 曲线用）：每 persona 每分钟一条，保留 7 天。"""
        try:
            hours = int(request.query.get("hours") or 24)
        except ValueError:
            return error_response("hours must be an integer", status_code=400)
        hours = max(1, min(168, hours))
        persona_key = str(request.query.get("persona_key") or "").strip()
        since = time.time() - hours * 3600
        try:
            if persona_key:
                rows = self.plugin.store.character_history(
                    persona_key, since=since
                )
            else:
                rows = []
                for item in self.plugin.store.list_characters():
                    rows.extend(
                        self.plugin.store.character_history(
                            str(item.get("persona_key") or "default"),
                            since=since,
                        )
                    )
        except Exception as exc:  # noqa: BLE001
            return error_response(f"history read failed: {exc}", status_code=500)
        rows.sort(key=lambda row: float(row.get("at") or 0.0))
        return json_response(
            {
                "hours": hours,
                "items": [
                    {
                        "persona_key": str(row.get("persona_key") or "default"),
                        "at": float(row.get("at") or 0.0),
                        "energy": round(float(row.get("energy") or 0.0), 4),
                        "mood": round(float(row.get("mood") or 0.0), 4),
                    }
                    for row in rows
                ],
            }
        )

    async def api_intents(self) -> Any:
        """最近的主动意图（M2）。"""
        plugin = self.plugin
        if not plugin.proactive_available:
            return json_response({"items": [], "enabled": False})
        try:
            limit = parse_limit(request.query.get("limit"))
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        rows = plugin.store.list_proactive_intents(limit=limit)
        return json_response(
            {
                "enabled": True,
                "items": [
                    {
                        "id": str(row.get("id") or ""),
                        "id_short": str(row.get("id") or "")[:8],
                        "session": str(row.get("session_id") or ""),
                        "persona_key": str(row.get("persona_key") or ""),
                        "kind": str(row.get("kind") or ""),
                        "content_hint": str(row.get("content_hint") or ""),
                        "status": str(row.get("status") or ""),
                        "confidence": round(float(row.get("confidence") or 0.0), 2),
                        "reason": str(row.get("reason") or ""),
                        "created_at": float(row.get("created_at") or 0.0),
                        "sent_at": row.get("sent_at"),
                    }
                    for row in rows
                ],
            }
        )

    async def api_intents_ack(self) -> Any:
        """把一条主动意图标为已接管（写操作，供宿主/页面确认）。"""
        plugin = self.plugin
        if not plugin.proactive_available:
            return error_response("proactive disabled", status_code=400)
        body = await _read_body()
        intent_id = _as_id(body.get("id"))
        if not intent_id:
            return error_response("id required", status_code=400)
        row = plugin.store.get_proactive_intent(intent_id)
        if row is None:
            return error_response("not found", status_code=404)
        plugin.store.update_proactive_status(intent_id, "acked")
        return json_response({"status": "acked"})

    # ------------------------------------------------------------------ 登录页账户
    async def api_auth_status(self) -> Any:
        """登录页首屏：是否已注册、当前会话是否有效。

        兼容两种调用方式：页面 bridge 用 `?token=` 传会话（bridge 不透传 Cookie），
        直接访问时退回 Cookie。
        """
        token = str(request.query.get("token") or "") or request.cookies.get(AUTH_COOKIE)
        try:
            data = await asyncio.to_thread(
                self.plugin.auth_service.status, token
            )
        except Exception as exc:  # noqa: BLE001
            return error_response(f"auth status failed: {exc}", status_code=500)
        headers = None
        if token and not data.get("authenticated"):
            headers = {"Set-Cookie": _clear_auth_cookie()}
        return json_response(data, headers=headers)

    async def api_auth_register(self) -> Any:
        """创建唯一账户（用户名 + 密码，无邮箱），成功后直接建立会话。"""
        body = await _read_body()
        try:
            token, account = await asyncio.to_thread(
                self.plugin.auth_service.register,
                str(body.get("username") or ""),
                str(body.get("password") or ""),
            )
        except AuthError as exc:
            return error_response(
                exc.message, status_code=_auth_status_code(exc.code), data={"code": exc.code}
            )
        except Exception as exc:  # noqa: BLE001
            return error_response(f"register failed: {exc}", status_code=500)
        return json_response(
            {
                "registered": True,
                "authenticated": True,
                "session_token": token,
                **account,
            },
            headers={"Set-Cookie": _auth_cookie(token)},
        )

    async def api_auth_login(self) -> Any:
        """用户名/密码登录，成功后写入会话 Cookie。"""
        body = await _read_body()
        try:
            token, account = await asyncio.to_thread(
                self.plugin.auth_service.login,
                str(body.get("username") or ""),
                str(body.get("password") or ""),
                client_key=str(request.client_host or ""),
            )
        except AuthError as exc:
            return error_response(
                exc.message, status_code=_auth_status_code(exc.code), data={"code": exc.code}
            )
        except Exception as exc:  # noqa: BLE001
            return error_response(f"login failed: {exc}", status_code=500)
        return json_response(
            {
                "registered": True,
                "authenticated": True,
                "session_token": token,
                **account,
            },
            headers={"Set-Cookie": _auth_cookie(token)},
        )

    async def api_auth_logout(self) -> Any:
        """退出登录并清掉 Cookie；bridge 场景用 body.token。"""
        body = await _read_body()
        token = str(body.get("token") or "") or request.cookies.get(AUTH_COOKIE)
        try:
            await asyncio.to_thread(self.plugin.auth_service.logout, token)
        except Exception:  # noqa: BLE001 - 登出失败也清 Cookie
            pass
        return json_response(
            {"authenticated": False}, headers={"Set-Cookie": _clear_auth_cookie()}
        )

    # ------------------------------------------------------------------ M4 策略可视化
    async def api_strategies(self) -> Any:
        """判定来源分布 / 相似度分桶 / 最近原因链（只读）。"""
        plugin = self.plugin
        try:
            rows = plugin.store.recent_turn_logs(200)
        except Exception as exc:  # noqa: BLE001
            return error_response(f"strategies read failed: {exc}", status_code=500)
        data = strategies.summarize_strategies(rows)
        try:
            data["override_audit"] = plugin.judge_override.audit(10)
        except Exception:  # noqa: BLE001
            data["override_audit"] = []
        data["expression_enabled"] = bool(
            getattr(plugin.cfg.expression, "enabled", False)
        )
        data["character_enabled"] = bool(
            getattr(plugin.cfg.character, "enabled", False)
        )
        return json_response(data)

    async def api_relation(self) -> Any:
        """关系张力时间序列（来自 turn_logs.decision_json.relationship）。"""
        try:
            limit = parse_limit(request.query.get("limit"))
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        session = str(request.query.get("session") or "")
        try:
            rows = self.plugin.store.recent_turn_logs(200)
        except Exception as exc:  # noqa: BLE001
            return error_response(f"relation read failed: {exc}", status_code=500)
        return json_response(
            {
                "session": session,
                "items": strategies.relation_series(
                    rows, session_id=session, limit=limit
                ),
            }
        )

    async def api_judge_override(self) -> Any:
        """一次性覆盖下一轮判定（写操作，10 分钟 TTL，用掉即删）。

        路由挂在 AstrBot 插件页面 bridge 下，只有已登录的面板会话能调到；
        插件层不再区分普通用户/管理员（与既有写路由一致）。
        """
        body = await _read_body()
        session_id = _as_id(body.get("session_id"))
        action = _as_id(body.get("action")).lower()
        if not session_id:
            return error_response("session_id required", status_code=400)
        if action not in VALID_ACTIONS:
            return error_response(
                f"action must be one of {list(VALID_ACTIONS)}", status_code=400
            )
        try:
            entry = self.plugin.judge_override.set(
                session_id, action, actor="page"
            )
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        except Exception as exc:  # noqa: BLE001
            return error_response(f"override failed: {exc}", status_code=500)
        return json_response(entry)

    async def api_health(self) -> Any:
        """健康检查。"""
        plugin = self.plugin
        return json_response(
            {
                "db": plugin.store.health(),
                "archive_queue": plugin.archive_queue_size(),
                "aggregation_active": len(plugin.aggregation.active_rounds()),
                "longterm": {
                    "enabled": plugin.lt is not None,
                    "items": plugin.lt.stats()["items"] if plugin.lt else 0,
                },
                "selfcheck": selfcheck.run(plugin),
                "extensions": registry.registered_counts(),
            }
        )

    async def api_selfcheck(self) -> Any:
        """自检清单（页面红条与 `/ctm doctor` 共用同一份判定）。"""
        return json_response(selfcheck.run(self.plugin))


ROUTES = (
    ("/{plugin}/overview", "api_overview", ("GET",), "CTM overview"),
    ("/{plugin}/turns", "api_turns", ("GET",), "Recent turn decisions"),
    ("/{plugin}/topics", "api_topics", ("GET",), "Recent topics"),
    ("/{plugin}/memories", "api_memories", ("GET",), "Recent long-term memories"),
    ("/{plugin}/character", "api_character", ("GET",), "Character state (M1)"),
    ("/{plugin}/capabilities", "api_capabilities", ("GET",), "Platform capabilities (M6)"),
    ("/{plugin}/character/history", "api_character_history", ("GET",), "Character history for charts"),
    ("/{plugin}/intents", "api_intents", ("GET",), "Proactive intents (M2)"),
    ("/{plugin}/intents/ack", "api_intents_ack", ("POST",), "Ack proactive intent"),
    ("/{plugin}/auth/status", "api_auth_status", ("GET",), "Local account status"),
    ("/{plugin}/auth/register", "api_auth_register", ("POST",), "Register local account"),
    ("/{plugin}/auth/login", "api_auth_login", ("POST",), "Login local account"),
    ("/{plugin}/auth/logout", "api_auth_logout", ("POST",), "Logout local account"),
    ("/{plugin}/strategies", "api_strategies", ("GET",), "Judge strategy stats (M4)"),
    ("/{plugin}/relation", "api_relation", ("GET",), "Tension series (M4)"),
    ("/{plugin}/judge/override", "api_judge_override", ("POST",), "One-shot judge override (M4)"),
    ("/{plugin}/health", "api_health", ("GET",), "Health"),
    ("/{plugin}/selfcheck", "api_selfcheck", ("GET",), "Self check"),
    # 写操作（页面从 bridge 的 apiPost 调用）
    ("/{plugin}/memory/detail", "api_memory_detail", ("GET",), "Long-term memory detail + evidence"),
    ("/{plugin}/memory/trace", "api_memory_trace", ("GET",), "Last recall trace and lifecycle stats"),
    ("/{plugin}/memory/recall-test", "api_memory_recall_test", ("GET",), "Recall test for a scope/query"),
    ("/{plugin}/longterm/archive", "api_longterm_archive", ("POST",), "Archive long-term memory"),
    ("/{plugin}/longterm/restore", "api_longterm_restore", ("POST",), "Restore long-term memory"),
    ("/{plugin}/longterm/edit", "api_longterm_edit", ("POST",), "Edit long-term memory"),
    ("/{plugin}/longterm/delete", "api_longterm_delete", ("POST",), "Delete long-term memory"),
    ("/{plugin}/longterm/stale", "api_longterm_stale", ("POST",), "Mark long-term memory stale"),
    ("/{plugin}/memory/delete", "api_memory_delete", ("POST",), "Delete short-term memory"),
    ("/{plugin}/memory/edit", "api_memory_edit", ("POST",), "Edit short-term memory"),
)


def register_page_api(context: Any, plugin: Any, provider: Any = None) -> bool:
    """注册页面只读路由；失败只告警，不影响插件主流程。

    Args:
        context: AstrBot 插件上下文。
        plugin: CTM 插件实例（注册时的兜底）。
        provider: 可选，返回当前活跃实例的回调；重载后页面仍能读到新实例。

    Returns:
        是否注册成功。
    """
    if not WEB_API_AVAILABLE:
        logger.info(f"[{PLUGIN_NAME}] 页面后端未注册：当前 AstrBot 不支持 api.web")
        return False
    api = PageApi(plugin, provider=provider)
    try:
        for route, handler_name, methods, desc in ROUTES:
            context.register_web_api(
                route.format(plugin=PLUGIN_NAME),
                getattr(api, handler_name),
                list(methods),
                desc,
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[{PLUGIN_NAME}] 注册页面后端失败：{exc}")
        return False
    logger.info(f"[{PLUGIN_NAME}] 页面后端已注册 {len(ROUTES)} 个只读路由")
    return True
