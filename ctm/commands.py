"""`/ctm` 管理命令：只做查看与人工修正，不参与每轮热路径。"""

from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import selfcheck
from .bindings import describe as describe_binding
from .bounded import bounded_add
from .core.injection import InjectionBuilder
from .observability import LogCode, log_event
from .params import parse_int_in_range
from .shared.session_groups import alias_for_session, canonical_session
from . import character as character_mod

USAGE = """CTM 管理命令：
/ctm status              当前会话话题栈、关系状态、预算
/ctm topics              最近话题及摘要
/ctm memory list [type]  列出记忆（type=summary/assertion/episode）
/ctm memory edit <id> <content>  修正记忆（降权 + 记录 corrected_count）
/ctm memory delete <id>  删除记忆
/ctm memory pin <id>     置顶（提高重要度）
/ctm longterm list       列出长期记忆
/ctm longterm delete <id> 删除长期记忆
/ctm forget <id前缀>     撤销误写入的长期记忆（别名 longterm delete）
/ctm stale list           列出疑似过期的配置/版本类事实
/ctm stale mark <id前缀>  把一条过期事实标为 stale（不再注入）
/ctm character           查看本会话 persona 的角色状态（M1）
/ctm rest [minutes]      让角色现在开始白天休息（恢复精力，默认 rest_duration_minutes）
/ctm sessions            列出最近的会话 ID（用于设置共享记忆）
/ctm qzone status|post <text>|reply  检测/手动测试 QQ空间发布与评论回复
/ctm intents [n]         查看最近的主动意图（M2）
/ctm expression off|on|status  本会话临时关闭/开启分句（EVL）
/ctm persona status|diff|log|revert|anchor show|reset confirm  人格状态层
/ctm sleep [status|decide]  今晚人格就寝时间（默认 20:00 后由模型决定）
/ctm reset-auth confirm  删除本地账户与会话（忘记密码时用，危险）
/ctm switch hard         显式硬切换（等价 /new，仅非紧急场景）
/ctm export              导出本会话 JSON
/ctm replay <turn_id>    回放某轮决策与注入内容
/ctm why                 回放本会话上一轮的判定原因（动作/相似度/来源）
/ctm purge <会话前缀>    按 session 前缀清理测试会话数据（危险，仅管理员）
/ctm health              适配器 / DB / 队列健康检查
/ctm doctor              自检：白名单 / handler 绑定 / 入口心跳 / DB / 版本
/ctm 自检                同上（中文别名）
"""


class CtmCommands:
    """命令分发器。"""

    def __init__(self, plugin: Any) -> None:
        """初始化。

        Args:
            plugin: 插件实例（duck typing 使用其公开属性）。
        """
        self._plugin = plugin

    async def dispatch(self, event: Any, raw: str) -> str:
        """解析并执行子命令。"""
        parts = (raw or "").strip().split()
        if parts and parts[0].startswith("/"):
            parts = parts[1:]
        if parts and parts[0] in {"ctm", "topicweave", "话题织机"}:
            parts = parts[1:]
        if not parts:
            return USAGE
        command, args = parts[0], parts[1:]
        if command == "status":
            return await self.status(event, args)
        if command == "topic":
            return await self.topic(event, args)
        if command == "topics":
            return await self.topics(event, args)
        if command == "memory":
            return await self.memory(event, args)
        if command == "longterm":
            return await self.longterm(event, args)
        if command == "sessions":
            return await self.sessions(event, args)
        if command == "qzone":
            return await self.qzone(event, args)
        if command == "forget":
            return await self.forget(event, args)
        if command == "persona":
            return await self.persona(event, args)
        if command == "sleep":
            return await self.sleep(event, args)
        if command == "stale":
            return await self.stale(event, args)
        if command == "character":
            return await self.character(event, args)
        if command == "rest":
            return await self.rest(event, args)
        if command == "intents":
            return await self.intents(event, args)
        if command == "expression":
            return await self.expression(event, args)
        if command == "reset-auth":
            return await self.reset_auth(event, args)
        if command == "switch":
            return await self.switch_hard(event, args)
        if command == "export":
            return await self.export(event, args)
        if command == "replay":
            return await self.replay(event, args)
        if command == "why":
            return await self.why(event, args)
        if command == "purge":
            return await self.purge(event, args)
        if command == "health":
            return await self.health(event, args)
        if command in ("doctor", "selfcheck", "check", "自检"):
            return await self.doctor(event, args)
        return USAGE

    async def status(self, event: Any, args: list[str]) -> str:
        """`/ctm status`：话题栈 + 关系 + 预算使用。"""
        plugin = self._plugin
        session_id = str(getattr(event, "unified_msg_origin", ""))
        state = plugin.topic_sm.load(session_id)
        relationship = plugin.relationship.load(session_id)
        diag = plugin.diag.as_dict()
        lines = [
            f"模式：{plugin.cfg.topic.mode}"
            + ("（调试空跑）" if plugin.cfg.topic.debug_mode else ""),
            f"话题：{state.current_topic or '（无）'}",
            f"栈深：{len(state.stack)}  turns_since_switch={state.turns_since_switch}",
            f"亲密度：{relationship.intimacy:.2f}  张力：{relationship.tension:.2f}",
            f"预算：{plugin.cfg.memory.injection_budget_tokens} tokens",
            f"当前注入：{diag['injected_tokens']} tokens / 丢弃 {diag['dropped_items']} 条",
            f"入口：entries={diag['entries']} decisions={diag['decisions']} "
            f"skips={diag['skips']}",
            f"长期记忆：{plugin.lt.stats()['items']} 条" if plugin.lt else "长期记忆：未启用",
            f"诊断：{json.dumps(diag, ensure_ascii=False)}",
        ]
        return "\n".join(lines)

    async def topic(self, event: Any, args: list[str]) -> str:
        """`/ctm topic ...`：模式与话题操作。"""
        plugin = self._plugin
        session_id = str(getattr(event, "unified_msg_origin", ""))
        action = args[0] if args else "status"
        if action == "status":
            state = plugin.topic_sm.load(session_id)
            disabled = plugin.is_topic_disabled(session_id)
            return "\n".join(
                [
                    f"模式：{plugin.cfg.topic.mode}"
                    + ("（调试空跑）" if plugin.cfg.topic.debug_mode else ""),
                    f"本会话：{'已关闭自动判定' if disabled else '启用'}",
                    f"当前话题：{state.current_topic or '（无）'}  栈深：{len(state.stack)}",
                    f"判定：{'开' if plugin.cfg.topic.judge_enabled else '关'}"
                    f"，自动切换阈值 {plugin.cfg.topic.auto_threshold}",
                    f"聚合：{'开' if plugin.cfg.topic.aggregation_enabled else '关'}"
                    f"（防抖 {plugin.cfg.topic.aggregation_debounce_seconds}s）",
                ]
            )
        if action == "new":
            title = " ".join(args[1:]).strip()
            return await plugin.manual_new_topic(event, title)
        if action == "forget":
            signal = plugin.perception.extract(event)
            state = plugin.topic_sm.load(session_id)
            plugin.topic_sm.hard_switch(signal, state)
            return "已忘记当前话题，下一条消息将重新建档。"
        if action in {"off", "on"}:
            if action == "off":
                plugin.set_topic_disabled(session_id, True)
                return "本会话已关闭自动话题判定（长期记忆不受影响）。"
            plugin.set_topic_disabled(session_id, False)
            return "本会话已恢复自动话题判定。"
        return "用法：/ctm topic status|new [标题]|forget|off|on"

    async def topics(self, event: Any, args: list[str]) -> str:
        """`/ctm topics`：最近话题列表。"""
        limit = _int_arg(args, 10)
        session_id = str(getattr(event, "unified_msg_origin", ""))
        rows = self._plugin.store.list_topics(session_id, limit=limit)
        if not rows:
            return "（无话题记录）"
        lines = []
        for row in rows:
            summary = str(row.get("summary") or "").splitlines()
            first = summary[0][:40] if summary else ""
            lines.append(
                f"#{row['id']} [{row['status']}] {row['title']}"
                + (f" — {first}" if first else "")
            )
        return "\n".join(lines)

    async def memory(self, event: Any, args: list[str]) -> str:
        """`/ctm memory ...`：CTM 短期记忆子命令。"""
        if not args:
            return "用法：/ctm memory list|edit|delete|pin ..."
        action, rest = args[0], args[1:]
        session_id = canonical_session(
            str(getattr(event, "unified_msg_origin", "")),
            getattr(getattr(self._plugin, "cfg", None), "memory", None).shared_sessions
            if getattr(getattr(self._plugin, "cfg", None), "memory", None)
            else None,
        )
        if action == "list":
            memory_type = rest[0] if rest else ""
            types = [memory_type] if memory_type else [
                "summary",
                "assertion",
                "episode",
            ]
            rows = self._plugin.store.fetch_memories(session_id, types, limit=10)
            if not rows:
                return "（无记忆）"
            return "\n".join(
                f"#{row['id']} [{row['type']}] {str(row['content'])[:80]}"
                for row in rows
            )
        if action in {"edit", "delete", "pin"} and len(rest) >= 1:
            try:
                memory_id = int(rest[0])
            except ValueError:
                return "记忆 ID 必须是整数。"
            if action == "delete":
                deleted = self._plugin.store.delete_memory(memory_id)
                self._plugin.memory.invalidate_cache()
                return "已删除。" if deleted else "未找到该记忆。"
            if action == "pin":
                self._plugin.store.adjust_importance(memory_id, 0.2)
                self._plugin.memory.invalidate_cache()
                return "已提高重要度。"
            content = " ".join(rest[1:]).strip()
            if not content:
                return "用法：/ctm memory edit <id> <content>"
            self._plugin.store.mark_corrected(memory_id)
            self._plugin.store.update_memory_content(memory_id, content)
            self._plugin.memory.invalidate_cache()
            log_event(LogCode.DECISION, session_id=session_id, action="memory_edit")
            return "已修正并降权。"
        return "用法：/ctm memory list|edit|delete|pin ..."

    async def longterm(self, event: Any, args: list[str]) -> str:
        """`/ctm longterm ...`：长期记忆子命令。"""
        plugin = self._plugin
        if plugin.lt is None:
            return "长期记忆未启用。"
        platform_id, sender_id, group_id, is_group, _mem_session = (
            plugin.memory_caller._identity_for_event(event)
        )
        session_id = str(getattr(event, "unified_msg_origin", ""))
        action = args[0] if args else "list"
        if action == "list":
            rows = plugin.lt.store.list_scope(
                "user", f"{platform_id}:{sender_id}", statuses=("active",), limit=20
            )
            if not rows:
                return "（无长期记忆）"
            return "\n".join(
                f"{row['id'][:8]} [{row['kind']}] {str(row['content'])[:80]}"
                for row in rows
            )
        if action == "delete" and len(args) >= 2:
            prefix = args[1]
            rows = plugin.lt.store.list_scope(
                "user", f"{platform_id}:{sender_id}", statuses=("active",), limit=100
            )
            for row in rows:
                if str(row["id"]).startswith(prefix):
                    result = plugin.memory_caller.revoke_longterm(
                        event, str(row["id"])
                    )
                    return "已删除。" if result.ok else "未找到该记忆。"
            return "未找到该记忆。"
        return "用法：/ctm longterm list|delete <id前缀>"

    async def sessions(self, event: Any, args: list[str]) -> str:
        """`/ctm sessions`：列出最近会话 ID，方便在设置里填共享记忆列表。"""
        plugin = self._plugin
        try:
            rows = plugin.store.recent_sessions(limit=30)
        except Exception:  # noqa: BLE001
            rows = []
        if not rows:
            return "（暂无会话）"
        groups = getattr(getattr(plugin, "cfg", None), "memory", None)
        groups = getattr(groups, "shared_sessions", {}) if groups else {}
        lines = ["最近会话（设置 → 记忆 → 共享记忆的会话列表 可填 session_id）："]
        for row in rows:
            sid = str(row.get("session_id") or "")
            if not sid:
                continue
            alias = alias_for_session(sid, groups)
            tag = f"共享:{alias}" if alias else "未共享"
            try:
                when = time.strftime(
                    "%Y-%m-%d %H:%M", time.localtime(float(row.get("updated_at") or 0))
                )
            except (TypeError, ValueError, OSError):
                when = "-"
            lines.append(f"{sid}  [{tag}]  {when}")
        return "\n".join(lines)

    async def qzone(self, event: Any, args: list[str]) -> str:
        """`/ctm qzone status|post <text>`：检测并手动测试 QQ空间插件集成。"""
        plugin = self._plugin
        from .integrations.qzone import find_qzone_plugin, publish_qzone_text

        action = args[0] if args else "status"
        if action == "status":
            found = find_qzone_plugin()
            enabled = bool(getattr(plugin.cfg.proactive, "qzone_enabled", True))
            if found is None:
                return "未检测到已加载的 astrbot_plugin_qzone；主动发 QQ 空间会自动跳过。"
            reply_enabled = bool(getattr(plugin.cfg.proactive, "qzone_reply_enabled", True))
            return (
                "已检测到 astrbot_plugin_qzone（qzone_api 可用）；"
                f"主动发 QQ 空间：{'开' if enabled else '关'}；"
                f"随机回复评论：{'开' if reply_enabled else '关'}。"
            )
        if action == "post":
            text = " ".join(args[1:]).strip()
            if not text:
                return "用法：/ctm qzone post <文本>"
            if find_qzone_plugin() is None:
                return "未检测到已加载的 astrbot_plugin_qzone。"
            result = await publish_qzone_text(text)
            if result.get("ok"):
                return "已发布到 QQ 空间。"
            return f"发布失败：{result.get('error') or 'unknown'}"
        if action == "reply":
            if find_qzone_plugin() is None:
                return "未检测到已加载的 astrbot_plugin_qzone。"
            ok = await plugin.trigger_qzone_reply()
            return "已回复一条空间评论。" if ok else "没有找到未回复的一级评论（或发布失败，详见日志）。"
        return "用法：/ctm qzone status|post <文本>|reply"

    async def forget(self, event: Any, args: list[str]) -> str:
        """`/ctm forget <id前缀>`：撤销误写入的长期记忆（memory.revoke 入口）。"""
        plugin = self._plugin
        if plugin.lt is None:
            return "长期记忆未启用。"
        if not args:
            return "用法：/ctm forget <id前缀>"
        prefix = str(args[0]).strip()
        if not prefix:
            return "用法：/ctm forget <id前缀>"
        try:
            platform_id, sender_id, group_id, is_group, _mem_session = (
                plugin.memory_caller._identity_for_event(event)
            )
            rows = plugin.lt.list_items(
                platform_id=platform_id,
                sender_id=sender_id,
                group_id=group_id,
                is_group=is_group,
                limit=200,
            )
        except Exception:  # noqa: BLE001
            rows = []
        for row in rows:
            if str(row.get("id", "")).startswith(prefix):
                result = plugin.memory_caller.revoke_longterm(
                    event, str(row.get("id", ""))
                )
                return "已撤销。" if result.ok else "撤销失败。"
        return "未找到该记忆。"

    async def persona(self, event: Any, args: list[str]) -> str:
        """`/ctm persona status|diff|log|revert|anchor ...`：查看、审计与回滚人格状态。"""
        plugin = self._plugin
        cfg = getattr(getattr(plugin, "cfg", None), "persona", None)
        if cfg is None or not cfg.enabled:
            return "人格状态层未开启（persona.enabled=false）。"
        caller = getattr(plugin, "persona_caller", None)
        if caller is None:
            return "人格状态层不可用。"
        session_id = str(getattr(event, "unified_msg_origin", "") or "")
        key = await caller.persona_key_for(session_id)
        action = args[0] if args else "status"
        if action == "status":
            snap = caller.snapshot(key)
            state = snap.get("state") or {}
            return (
                f"persona={key} v={state.get('version', 0)} drift={snap.get('drift', 0)}\n"
                f"L={state.get('L', {})}\nM={state.get('M', {})}\nS={state.get('S', {})}"
            )
        if action == "diff":
            snap = caller.snapshot(key)
            diff = snap.get("diff") or {}
            if not diff:
                return "当前 L 与锚点一致。"
            return "\n".join(
                f"{dim}: {item.get('value')} (anchor {item.get('anchor')}, delta {item.get('delta'):+})"
                for dim, item in diff.items()
            )
        if action == "log":
            layer = ""
            since = 0.0
            i = 1
            while i < len(args):
                if args[i] == "--layer" and i + 1 < len(args):
                    layer = args[i + 1].upper()
                    i += 2
                    continue
                if args[i] == "--since" and i + 1 < len(args):
                    value = args[i + 1].lower()
                    try:
                        if value.endswith("d"):
                            since = time.time() - float(value[:-1]) * 86400
                        else:
                            since = time.time() - float(value) * 3600
                    except ValueError:
                        pass
                    i += 2
                    continue
                i += 1
            rows = plugin.store.list_persona_changes(
                key, layer=layer, since=since, limit=20
            )
            if not rows:
                return "（无变更日志）"
            return "\n".join(
                f"{str(row.get('change_id'))[:8]} {row.get('layer')}.{row.get('field')} "
                f"{row.get('old_value')}→{row.get('new_value')} ({row.get('reason')})"
                for row in rows
            )
        if action == "revert":
            if len(args) < 2:
                return "用法：/ctm persona revert <change_id>"
            ok = caller.revoke(key, args[1])
            return "已回滚。" if ok else "回滚失败：找不到该变更或不是 L 层。"
        if action == "anchor":
            from .persona.state import build_anchor
            from .persona.store import load_state, save_state

            if len(args) < 2 or args[1] == "show":
                state = load_state(plugin.store, key, cfg)
                return f"anchor={state.anchor}"
            if args[1] == "reset":
                if len(args) < 3 or args[2] != "confirm":
                    return "重置锚点需要确认：/ctm persona anchor reset confirm"
                state = load_state(plugin.store, key, cfg)
                state.anchor = build_anchor(cfg)
                state.L = dict(state.anchor)
                state.version = int(state.version or 0) + 1
                save_state(plugin.store, state)
                return "锚点与 L 已重置。"
            return "用法：/ctm persona anchor show|reset confirm"
        return "用法：/ctm persona status|diff|log [--layer L] [--since 7d]|revert <id>|anchor show|reset confirm"

    async def sleep(self, event: Any, args: list[str]) -> str:
        """`/ctm sleep [status|decide]`：查看/强制重算今晚的人格就寝时间。"""
        plugin = self._plugin
        cfg = getattr(getattr(plugin, "cfg", None), "persona", None)
        if cfg is None or not cfg.enabled or not cfg.sleep_decision_enabled:
            return "夜晚就寝决策未启用（需要 persona.enabled=true 且 sleep_decision_enabled=true）。"
        caller = getattr(plugin, "persona_caller", None)
        if caller is None:
            return "人格状态层不可用。"
        session_id = str(getattr(event, "unified_msg_origin", "") or "")
        key = await caller.persona_key_for(session_id)
        action = args[0] if args else "status"
        plan = await caller.get_sleep_plan(
            key, session_id, now=time.time(), force=(action == "decide")
        )
        if not isinstance(plan, dict):
            return "现在还没到就寝决策时间（默认 20:00 后）；今晚按基础作息。"
        return (
            f"今晚（{plan.get('night_date')}）就寝：{plan.get('bedtime')} "
            f"[{plan.get('source')}] {plan.get('reason', '')}"
        )

    async def stale(self, event: Any, args: list[str]) -> str:
        """`/ctm stale ...`：列出 / 标记疑似过期的长期记忆事实。"""
        plugin = self._plugin
        if plugin.lt is None:
            return "长期记忆未启用。"
        platform_id = _platform_id(event)
        sender_id = _sender_id(event)
        group_id = str(getattr(event, "get_group_id", lambda: "")() or "")
        is_group = bool(group_id)
        session_id = str(getattr(event, "unified_msg_origin", ""))
        action = args[0] if args else "list"
        if action == "list":
            rows = plugin.lt.list_stale_candidates(
                platform_id=platform_id,
                sender_id=sender_id,
                group_id=group_id,
                is_group=is_group,
                limit=20,
            )
            if not rows:
                return "（没有疑似过期的配置/版本类事实）"
            return "\n".join(
                f"{row['id'][:8]} [{row['kind']}] {str(row['content'])[:80]}"
                for row in rows
            )
        if action == "mark" and len(args) >= 2:
            prefix = args[1]
            rows = plugin.lt.store.list_scope(
                "user", f"{platform_id}:{sender_id}", statuses=("active",), limit=200
            )
            for row in rows:
                if str(row["id"]).startswith(prefix):
                    marked = plugin.lt.mark_stale(
                        session_id=session_id,
                        platform_id=platform_id,
                        sender_id=sender_id,
                        group_id=group_id,
                        is_group=is_group,
                        memory_id=str(row["id"]),
                    )
                    return "已标为 stale（不再注入）。" if marked else "该记忆不在你的作用域。"
            return "未找到该记忆。"
        return "用法：/ctm stale list|mark <id前缀>"

    async def expression(self, event: Any, args: list[str]) -> str:
        """`/ctm expression off|on|status`：本会话临时关闭/开启 EVL 分句。"""
        plugin = self._plugin
        session_id = str(getattr(event, "unified_msg_origin", ""))
        action = (args[0] if args else "status").lower()
        if action == "off":
            plugin.set_expression_disabled(session_id, True)
            return "本会话已关闭表达变异（分句），回复将保持原始文本。"
        if action == "on":
            plugin.set_expression_disabled(session_id, False)
            return "本会话已开启表达变异（分句）。"
        if action == "status":
            enabled = bool(getattr(plugin.cfg, "evl", None) and plugin.cfg.evl.enabled)
            return (
                f"表达变异（分句）：全局{'开' if enabled else '关'}，"
                f"本会话{'已关闭' if plugin.is_expression_disabled(session_id) else '开启'}"
            )
        return "用法：/ctm expression off|on|status"

    async def character(self, event: Any, args: list[str]) -> str:
        """`/ctm character`：查看本会话 persona 的角色状态与最近演进原因（M1）。"""
        plugin = self._plugin
        cfg = plugin.cfg.character
        if not cfg.enabled:
            return "角色状态未启用（character.enabled=false）。"
        session_id = str(getattr(event, "unified_msg_origin", ""))
        persona_key = await plugin.persona_key_for(session_id)
        now = time.time()
        state = plugin.load_character_state(persona_key)
        if state is None:
            state = character_mod.initial(persona_key, now, cfg)
        state = character_mod.advance(state, now, cfg)
        context = character_mod.time_context(
            now, plugin.store.session_last_active(session_id), cfg
        )
        reasons = "；".join(state.reasons) or "（无）"
        return "\n".join(
            [
                f"角色状态：persona={persona_key}",
                f"精力 {state.energy:.2f}（{character_mod.energy_level(state.energy)}）"
                f"  心情 {state.mood:.2f}（{character_mod.MOOD_STATE_CN.get(state.mood_state, state.mood_state)}）"
                f"  健康 {state.health:.2f}（{character_mod.HEALTH_STATE_CN.get(state.health_state, state.health_state)}）",
                f"情绪滑块：一次只变一个方向（当前 {character_mod.MOOD_STATE_CN.get(state.mood_state, state.mood_state)}）",
                f"时段：{context}",
                f"最近演进：{reasons}",
                f"注入：{'开' if cfg.inject else '关'}"
                f"（≤{cfg.max_inject_chars} 字）"
                f"  大致睡眠 {cfg.sleep_start}-{cfg.sleep_end}"
                f"（±{cfg.sleep_fuzz_minutes} 分钟）",
            ]
        )

    async def rest(self, event: Any, args: list[str]) -> str:
        """`/ctm rest [minutes]`：让角色开始一段白天休息，结算时恢复精力。"""
        plugin = self._plugin
        cfg = plugin.cfg.character
        if not cfg.enabled:
            return "角色状态未启用（character.enabled=false）。"
        minutes = int(getattr(cfg, "rest_duration_minutes", 45) or 45)
        if args:
            try:
                minutes = int(args[0])
            except (TypeError, ValueError):
                return "用法：/ctm rest [minutes]（1–240）"
        if minutes < 1 or minutes > 240:
            return "休息分钟数需在 1–240 之间。"
        session_id = str(getattr(event, "unified_msg_origin", ""))
        persona_key = await plugin.persona_key_for(session_id)
        now = time.time()
        state = plugin.load_character_state(persona_key)
        if state is None:
            state = character_mod.initial(persona_key, now, cfg)
        state = character_mod.advance(state, now, cfg)
        extra = dict(state.extra)
        extra["_rest_start"] = now
        extra["_rest_until"] = now + minutes * 60
        state = replace(state, extra=extra, updated_at=now)
        plugin.save_character_state(state)
        rate = float(getattr(cfg, "rest_recover_per_hour", 0.12) or 0.0)
        return f"{persona_key} 开始休息 {minutes} 分钟；结束结算时按 {rate:.2f}/小时恢复精力。"

    async def intents(self, event: Any, args: list[str]) -> str:
        """`/ctm intents`：查看最近的主动意图与投递状态（M2）。"""
        plugin = self._plugin
        if not plugin.proactive_available:
            return "主动行为未启用（proactive.enabled=false）。"
        limit = _int_arg(args, 10)
        rows = plugin.store.list_proactive_intents(limit=limit)
        if not rows:
            return "（没有主动意图记录）"
        return "\n".join(
            f"{row['id'][:8]} [{row['status']}] {row['kind']} "
            f"{str(row['content_hint'])[:40]}"
            for row in rows
        )

    async def reset_auth(self, event: Any, args: list[str]) -> str:
        """`/ctm reset-auth confirm`：删除本地账户与会话（忘记密码时用）。"""
        plugin = self._plugin
        if not args or args[0] != "confirm":
            return (
                "危险操作：会删除本地账户和全部登录会话（不改记忆数据）。"
                "确认请发送：/ctm reset-auth confirm"
            )
        try:
            deleted = plugin.store.delete_local_account()
        except Exception as exc:  # noqa: BLE001
            return f"重置失败：{exc}"
        log_event(
            LogCode.DECISION,
            session_id=str(getattr(event, "unified_msg_origin", "") or ""),
            action="reset_auth",
            deleted=bool(deleted),
        )
        return (
            "已删除本地账户与全部会话，请回到登录页重新注册。"
            if deleted
            else "当前没有本地账户。"
        )

    async def switch_hard(self, event: Any, args: list[str]) -> str:
        """`/ctm switch hard`：显式硬切。"""
        if not args or args[0] != "hard":
            return "用法：/ctm switch hard"
        session_id = str(getattr(event, "unified_msg_origin", ""))
        signal = self._plugin.perception.extract(event)
        state = self._plugin.topic_sm.load(session_id)
        self._plugin.topic_sm.hard_switch(signal, state)
        self._plugin.store.bump_session_revision(session_id)
        log_event(LogCode.DECISION, session_id=session_id, action="hard_switch")
        return "已硬切换（旧话题已归档）。"

    async def export(self, event: Any, args: list[str]) -> str:
        """`/ctm export`：导出会话 JSON 到插件数据目录。"""
        session_id = str(getattr(event, "unified_msg_origin", ""))
        is_admin = bool(getattr(event, "is_admin", lambda: False)())
        is_private = not bool(getattr(event, "get_group_id", lambda: "")() or "")
        if not is_private and not is_admin:
            return "群聊中导出数据需管理员权限。"
        data = self._plugin.store.export_session(session_id)
        export_dir = Path(self._plugin.data_dir) / "exports"
        export_dir.mkdir(parents=True, exist_ok=True)
        safe_name = session_id.replace(":", "_").replace("/", "_")[-60:]
        path = export_dir / f"{safe_name}.json"
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return f"已导出到：{path}"

    async def replay(self, event: Any, args: list[str]) -> str:
        """`/ctm replay <turn_id>`：回放决策。"""
        if not args:
            return "用法：/ctm replay <turn_id>"
        log = self._plugin.store.get_turn_log(args[0])
        if not log:
            return "未找到该轮次。"
        decision = log.get("decision_json") or "{}"
        try:
            parsed = json.loads(decision)
        except ValueError:
            parsed = {}
        return (
            f"turn={log.get('turn_id')}\n"
            f"action={parsed.get('topic_action')} persona={parsed.get('persona_mode')}\n"
            f"tokens={log.get('injected_tokens')} dropped={log.get('dropped_items')}"
        )

    async def why(self, event: Any, args: list[str]) -> str:
        """`/ctm why`：回放本会话上一轮的判定原因（问题 9）。"""
        session_id = str(getattr(event, "unified_msg_origin", ""))
        logs = self._plugin.store.list_turn_logs(session_id, limit=1)
        if not logs:
            return "（本会话还没有决策日志）"
        row = logs[0]
        try:
            decision = json.loads(row.get("decision_json") or "{}")
        except (ValueError, TypeError):
            decision = {}
        if not isinstance(decision, dict):
            decision = {}
        judge_verdict = decision.get("judge_verdict") or ""
        judge_source = decision.get("judge_source") or ""
        judge_sim = decision.get("judge_similarity")
        judge_reason = decision.get("judge_reason") or ""
        lines = [
            f"turn={row.get('turn_id')}",
            f"话题动作：{decision.get('topic_action') or '（无）'}"
            f"  人格：{decision.get('persona_mode') or '（无）'}",
        ]
        if judge_verdict:
            sim_text = f"{float(judge_sim):.2f}" if isinstance(judge_sim, (int, float)) else "?"
            lines.append(
                f"判定：{judge_verdict}（来源 {judge_source or '?'}，相似度 {sim_text}）"
            )
            if judge_reason:
                lines.append(f"判定理由：{judge_reason}")
        else:
            lines.append("判定：本轮没有记录话题判定（可能是指令/兜底/关闭判定）")
        dropped = decision.get("dropped_items") or []
        lines.append(
            f"注入：{row.get('injected_tokens') or 0} tokens，丢弃 {len(dropped)} 条"
        )
        if decision.get("reason"):
            lines.append(f"决策摘要：{decision.get('reason')}")
        mem = decision.get("memory_diag")
        lt_recall = decision.get("lt_recall")
        if isinstance(mem, dict) or isinstance(lt_recall, dict):
            mem = mem if isinstance(mem, dict) else {}
            consumed = decision.get("memory_consumed_tokens")
            if consumed is None:
                consumed = mem.get("consumed_tokens")
                if consumed is None and isinstance(lt_recall, dict):
                    consumed = lt_recall.get("tokens")
            lines.append(f"记忆消耗：{int(consumed or 0)} tokens")
            if mem.get("degraded"):
                reasons = mem.get("degraded_reasons") or []
                if not reasons and isinstance(lt_recall, dict) and lt_recall.get("degraded"):
                    reasons = [
                        f"longterm:{lt_recall.get('degraded_reason') or lt_recall.get('reason') or 'unknown'}"
                    ]
                lines.append(
                    "记忆召回：降级（策略=empty）"
                    + (f" 原因：{'；'.join(str(r) for r in reasons)}" if reasons else "")
                )
            conflicts = mem.get("conflict_flags") or []
            if conflicts:
                lines.append(f"记忆冲突：{len(conflicts)} 处")
                for flag in conflicts[:3]:
                    if isinstance(flag, dict):
                        lines.append(
                            f"  - {flag.get('reason', '')}：{str(flag.get('detail', ''))[:80]}"
                        )
            rounds = mem.get("agentic_rounds") or []
            if rounds:
                lines.append("agentic 轮次：")
                for item in rounds:
                    if isinstance(item, dict):
                        lines.append(
                            f"  - 第 {item.get('round', '?')} 轮：{item.get('consumed_tokens', 0)} tokens，游标 {item.get('cursor', '') or '无'}"
                        )
        persona = decision.get("persona_diag")
        if isinstance(persona, dict) or decision.get("persona_consumed_tokens"):
            p = persona if isinstance(persona, dict) else {}
            lines.append(
                f"[persona] native_persona_available={p.get('native_persona_available', False)} "
                f"id={p.get('native_persona_id', '') or '-'}"
            )
            render = p.get("render") if isinstance(p.get("render"), dict) else {}
            if render:
                lines.append(
                    f"  rendered={render.get('rendered', False)} tokens={render.get('tokens', 0)}/{render.get('max_tokens', 0)}"
                )
            lines.append(f"  turn_source: {decision.get('turn_source') or 'user_turn'}")
            lines.append(f"  scheduled_turn: {bool(decision.get('scheduled_turn'))}")
            observe = p.get("observe") if isinstance(p.get("observe"), dict) else {}
            if observe:
                lines.append(
                    f"  signals: {observe.get('signals', 0)} rejected={observe.get('rejected', {})} drift={observe.get('drift', 0)}"
                )
            consume = int(decision.get("persona_consumed_tokens") or 0)
            if consume:
                lines.append(f"  persona_consumed_tokens: {consume}")
        return "\n".join(lines)

    async def purge(self, event: Any, args: list[str]) -> str:
        """`/ctm purge <会话前缀>`：按 session 前缀清理数据（问题 8）。"""
        # 纵深防御：`on_command` 已统一校验管理员，这里再查一次——清理不可恢复，
        # 且与 `export()` 保持一致（复核报告问题 8 指出的"无权限门"）。
        is_admin = bool(getattr(event, "is_admin", lambda: False)())
        if not is_admin:
            return "此命令仅管理员可用（清理数据不可恢复）。"
        if not args:
            return "用法：/ctm purge <会话前缀>（会删除该前缀下所有会话/话题/记忆/日志）"
        prefix = args[0].strip()
        if len(prefix) < 4:
            return "前缀太短（至少 4 个字符），避免误删。"
        counts = self._plugin.store.purge_sessions(prefix)
        self._plugin.store.bump_session_revisions_prefix(prefix)
        detail = "，".join(f"{name}={count}" for name, count in counts.items() if count)
        total = sum(int(value) for value in counts.values())
        operator = _sender_id(event)
        log_event(
            LogCode.DECISION,
            session_id=prefix,
            action="purge",
            deleted=total,
            operator=operator or "-",
        )
        return f"已清理前缀「{prefix}」：共 {total} 行" + (f"（{detail}）" if detail else "")

    async def health(self, event: Any, args: list[str]) -> str:
        """`/ctm health`：DB / 队列 / handler 绑定 / 入口计数。"""
        plugin = self._plugin
        store_health = plugin.store.health()
        diag = plugin.diag.as_dict()
        binding = plugin.handler_binding
        lines = [
            f"store: {'ok' if store_health.get('ok') else 'error'} "
            f"{store_health.get('path', '')}",
            f"archive queue: {plugin.archive_queue_size()}",
            f"longterm: {'ok' if plugin.lt is not None else 'off'}",
            f"handlers: {describe_binding(binding)}",
            f"plugin_set: {plugin.plugin_set_state}",
            f"入口: entries={diag['entries']} decisions={diag['decisions']} "
            f"skips={diag['skips']} no_decision={diag['no_decision']} "
            f"llm_requests={diag['llm_requests']}",
        ]
        if diag["entries"] == 0 and diag["llm_requests"] > 0:
            lines.append(
                "⚠ 只有请求钩子被调用、消息入口从未进入：典型原因是同优先级的"
                "其他插件 stop_event() 抢占了事件，或本插件被全局白名单/会话级禁用。"
            )
        return "\n".join(lines)

    async def doctor(self, event: Any, args: list[str]) -> str:
        """`/ctm doctor`：一次性体检"插件到底有没有在工作"。"""
        session_id = str(getattr(event, "unified_msg_origin", "") or "")
        result = selfcheck.run(self._plugin, session_id)
        return selfcheck.format_text(result)


def _int_arg(args: list[str], default: int) -> int:
    return parse_int_in_range(
        args[0] if args else None, default=default, low=1, high=100
    )


def _platform_id(event: Any) -> str:
    getter = getattr(event, "get_platform_id", None)
    return str(getter() or "") if callable(getter) else ""


def _sender_id(event: Any) -> str:
    getter = getattr(event, "get_sender_id", None)
    return str(getter() or "") if callable(getter) else ""
