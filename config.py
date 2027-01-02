"""配置模型：与 `_conf_schema.json` 逐项对应的强类型配置。

约定（见 docs/DESIGN.md §6）：

* **默认值只写两处**：本文件与 `_conf_schema.json`；二者必须逐项一致，
  由测试断言（参考 msg_aggregator 的漂移教训：代码里是 True、面板里是 false，
  用户看到的值和实际生效的值不同，排障时极其误导）。
* 配置解析是**纯函数**：`load_config()` 不读写磁盘、不依赖插件实例，
  便于单测与热更新（后续 `/ctm` 面板改完配置可直接重建快照）。
* 非法值**回退到默认并记 WARN**，而不是让插件启动失败。

当前 v0.1 只落"形状"：字段、类型、默认值与分组；解析/校验逻辑留空，
见 `load_config()` 的 TODO。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from typing import Any

from .ctm.longterm.config import LongTermConfig
from .ctm.shared.session_groups import normalize_shared_sessions

PLUGIN_NAME = "astrbot_plugin_ctm"

# 话题动作策略（与 ctm.enums.SwitchStrategy 保持一致；此处不 import，避免配置层反向依赖核心层）
STRATEGY_OFF = "off"
STRATEGY_SOFT = "soft"
STRATEGY_HARD = "hard"

# 记忆后端名（与 ctm.adapters 的注册名一致）
BACKEND_SQLITE = "sqlite"
BACKEND_LIVING_MEMORY = "living_memory"
BACKEND_MEMORY_COMPANION = "memory_companion"


#: v0.8.5 及更早版本写进面板的聚合窗口默认值；v0.8.6 起改为 30/15。
#: 老配置会盖住新默认值，导致图片连发仍被 12 秒硬上限切成一图一轮。
LEGACY_AGGREGATION_MAX_WAIT = 12.0
LEGACY_AGGREGATION_ADAPTIVE_MAX = 6.0


@dataclass(frozen=True)
class TopicConfig:
    """话题状态机配置（对应 schema.topic）。

    Attributes:
        auto_switch_enabled: 是否自动判定话题变化。
        auto_switch_strategy: off / soft / hard。
        topic_threshold: 相似度阈值，低于该值才可能切话题。
        min_turns_before_switch: 新话题至少持续轮数。
        switch_cooldown_seconds: 两次切换的最小间隔。
        preserve_recent_topics: 注入候选里保留的最近话题数。
        sticky_keywords: 精确匹配的粘性关键词。
        sticky_regex: 正则形式的粘性规则。
        new_intent_markers: 新意图标记词。
    """

    auto_switch_enabled: bool = True
    auto_switch_strategy: str = STRATEGY_SOFT
    topic_threshold: float = 0.55
    min_turns_before_switch: int = 4
    switch_cooldown_seconds: int = 120
    preserve_recent_topics: int = 2
    sticky_keywords: tuple[str, ...] = (
        "承诺",
        "答应",
        "生日",
        "纪念日",
        "难过",
        "生病",
        "吵架",
        "对不起",
    )
    sticky_regex: tuple[str, ...] = ()
    new_intent_markers: tuple[str, ...] = ("另外", "话说", "换个话题", "对了", "突然想到")
    # 运行模式：off / mark / hint / auto（见 ctm.modes）
    mode: str = "hint"
    auto_threshold: float = 0.8
    debug_mode: bool = False
    new_conversation_notice: bool = False
    # 消息聚合（连发合并成一轮）
    aggregation_enabled: bool = True
    aggregation_debounce_seconds: float = 5.0
    aggregation_max_wait_seconds: float = 30.0
    # 自适应防抖：按 (会话, 用户) 最近的发消息间隔调整防抖窗口（v0.5.0）
    aggregation_adaptive_enabled: bool = True
    aggregation_adaptive_min_seconds: float = 0.8
    aggregation_adaptive_max_seconds: float = 15.0
    #: 含媒体轮次的独立窗口：相册间隔实测 16–25s，远慢于打字节奏。
    aggregation_media_window_seconds: float = 20.0
    aggregation_media_max_wait_seconds: float = 60.0
    # 话题判定（启发式 + 可选 LLM 兜底）
    judge_enabled: bool = True
    judge_provider_id: str = ""
    judge_always_llm: bool = False
    judge_sim_continue: float = 0.4
    judge_sim_new_topic: float = 0.2
    judge_time_gap_minutes: int = 45
    judge_min_message_length: int = 2
    #: 可对话内容最小长度（去空白/标点后）；短于它的短句不生成话题标题。
    min_conversational_chars: int = 2
    judge_short_message_length: int = 25
    judge_history_turns: int = 3
    judge_include_assistant_reply: bool = True
    judge_max_checks_per_hour: int = 30
    judge_timeout_seconds: float = 8.0
    judge_min_confidence: float = 0.6
    # 消息入口被抢占时，是否在请求钩子里兜底判定并注入提示
    detect_in_hook_enabled: bool = True


@dataclass(frozen=True)
class Weights:
    """记忆评分权重（对应 schema.memory.w_*）。

    Attributes:
        relevance: 相关性权重。
        salience: 情感显著性权重。
        recency: 新近度权重。
        usage: 使用反馈权重。
    """

    relevance: float = 0.45
    salience: float = 0.35
    recency: float = 0.15
    usage: float = 0.05

    def total(self) -> float:
        """返回权重和。

        Returns:
            四项权重之和；用于归一化与配置校验。
        """
        return self.relevance + self.salience + self.recency + self.usage


@dataclass(frozen=True)
class MemoryConfig:
    """记忆与预算配置（对应 schema.memory）。

    Attributes:
        injection_budget_tokens: 每轮注入 Token 预算。
        summary_limit: 话题摘要条数上限。
        assertion_limit: 断言条数上限。
        episode_limit: 情节条数上限。
        recency_half_life_days: 新近度半衰期（天）。
        weights: 评分权重。
        assertion_confidence_threshold: 断言入库阈值。
        episode_salience_threshold: 情节入库阈值。
    """

    injection_budget_tokens: int = 1000
    summary_limit: int = 2
    assertion_limit: int = 3
    episode_limit: int = 2
    recency_half_life_days: float = 14.0
    weights: Weights = field(default_factory=Weights)
    assertion_confidence_threshold: float = 0.55
    episode_salience_threshold: float = 0.6
    #: 哪些 session 共享一份记忆：alias -> [session_id, ...]
    shared_sessions: dict[str, list[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class RelationshipConfig:
    """关系状态配置（对应 schema.relationship）。

    Attributes:
        enabled: 是否启用关系状态。
        intimacy_decay_per_day: 亲密度每日衰减量。
        tension_decay_per_turn: 张力每轮衰减系数。
        promise_detection_enabled: 是否检测承诺。
    """

    enabled: bool = True
    intimacy_decay_per_day: float = 0.01
    tension_decay_per_turn: float = 0.98
    promise_detection_enabled: bool = True


@dataclass(frozen=True)
class AdapterConfig:
    """适配器配置（对应 schema.adapter）。

    Attributes:
        backend: sqlite / living_memory / memory_companion。
        fallback_sqlite: 外部适配器失败时是否回退 SQLite。
        fallback_markdown: 是否同步落人类可读 Markdown 备份。
    """

    backend: str = BACKEND_SQLITE
    fallback_sqlite: bool = True
    fallback_markdown: bool = True


@dataclass(frozen=True)
class InjectionConfig:
    """注入配置（对应 schema.injection）。

    Attributes:
        include_meta: 是否把注入元信息写进 Prompt。
        soft_boundary_once: 软边界提示是否只注入一次。
        max_prompt_growth_ratio: 注入量相对原 system_prompt 的上限比例。
    """

    include_meta: bool = False
    soft_boundary_once: bool = True
    max_prompt_growth_ratio: float = 0.25


@dataclass(frozen=True)
class ObservabilityConfig:
    """可观测性配置（对应 schema.observability）。

    Attributes:
        log_decisions: 是否记录每轮决策。
        log_dropped_items: 是否记录被预算丢弃的条目。
        log_level: 插件日志级别。
        log_redact: 日志中的记忆内容是否脱敏。
    """

    log_decisions: bool = True
    log_dropped_items: bool = True
    log_level: str = "INFO"
    log_redact: bool = True


@dataclass(frozen=True)
class CharacterConfig:
    """角色状态层配置（对应 schema.character，v0.9.0 起，默认开启）。

    Attributes:
        enabled: 是否启用角色状态层。
        inject: 是否把「角色此刻」段注入 Prompt。
        energy_decay_per_hour: 清醒时段每小时精力衰减（v0.9.0-preview.3 起调慢到 0.02）。
        energy_sleep_recover_per_hour: 睡眠时段每小时精力恢复。
        rest_recover_per_hour: 白天小憩/休息每小时精力恢复。
        rest_duration_minutes: 消息触发休息（午休/小憩等）默认持续分钟数。
        rest_idle_after_hours: 白天完全空闲多久后按休息恢复（0=关闭空闲休息）。
        mood_baseline: 心情回归基线。
        mood_regress_per_hour: 每小时向基线回归速度。
        sleep_start: 大致睡眠时段开始（HH:MM）。
        sleep_end: 大致睡眠时段结束（HH:MM）。
        sleep_fuzz_minutes: 作息浮动缓冲（分钟）；前后各缓冲一段，边界按半速恢复，
            不要求精确入睡/起床。
        late_night_energy_penalty: 深夜每轮额外扣的精力。
        max_inject_chars: 注入段最大字符数。
        timezone: 计算时段用的时区（来自 basic.timezone，不是独立面板键）。
    """

    enabled: bool = True
    inject: bool = True
    energy_decay_per_hour: float = 0.02
    energy_sleep_recover_per_hour: float = 0.18
    rest_recover_per_hour: float = 0.12
    rest_duration_minutes: int = 45
    rest_idle_after_hours: float = 2.0
    mood_baseline: float = 0.55
    mood_regress_per_hour: float = 0.05
    sleep_start: str = "23:30"
    sleep_end: str = "07:00"
    sleep_fuzz_minutes: int = 60
    late_night_energy_penalty: float = 0.02
    max_inject_chars: int = 60
    timezone: str = "Asia/Shanghai"


@dataclass(frozen=True)
class ProactiveConfig:
    """主动行为钩子配置（对应 schema.proactive，v0.9.0 起，默认开启）。

    Attributes:
        enabled: 是否启用主动行为。
        self_send: 无宿主插件接管时由 CTM 自己发送。
        quiet_hours: 静音时段（HH:MM-HH:MM，可跨天）。
        quiet_fuzz_minutes: 静音边界缓冲（分钟）；前后各放宽一段，适配不固定作息。
        min_silence_hours: 用户沉默多久才考虑主动。
        min_interval_hours: 两次主动的最小间隔。
        daily_cap: 每个会话每日主动上限。
        tension_threshold: 张力候选阈值。
        energy_floor: 精力低于它不主动。
        confidence_threshold: 候选置信度门槛。
        sources: 启用的候选源（promise/tension/follow_up/silence）。
        polish_provider_id: 可选润色模型；空=不润色。
        callback_plugins: 允许接管的宿主插件名；空=任意注册了钩子的插件。
        scan_interval_minutes: 后台扫描间隔（分钟）。
        allowed_platforms: 允许主动投递的平台名（空=全部）；用于避免串通道。
        qzone_enabled: 检测到 astrbot_plugin_qzone 时，随机时间主动发 QQ 空间说说。
        qzone_min_interval_hours: 两次 QQ 空间说说最小间隔（小时）。
        qzone_max_interval_hours: 两次 QQ 空间说说最大间隔（小时）。
        qzone_first_delay_minutes: 首次随机说说的最小延迟基准（分钟）。
        qzone_reply_enabled: 随机时间回复自己 QQ 空间说说下的一级评论。
        qzone_reply_first_delay_minutes: 首次回复的延迟基准（分钟）。
        qzone_reply_min_interval_hours/qzone_reply_max_interval_hours: 两次评论回复的随机间隔范围。
        timezone: 计算静音时段与每日上限用的时区（来自 basic.timezone）。
    """

    enabled: bool = True
    self_send: bool = True
    quiet_hours: str = "23:00-08:00"
    quiet_fuzz_minutes: int = 30
    min_silence_hours: int = 4
    min_interval_hours: int = 24
    daily_cap: int = 1
    tension_threshold: float = 0.35
    energy_floor: float = 0.3
    confidence_threshold: float = 0.35
    sources: tuple[str, ...] = ("promise", "tension", "follow_up", "silence")
    polish_provider_id: str = ""
    callback_plugins: tuple[str, ...] = ()
    scan_interval_minutes: int = 10
    allowed_platforms: tuple[str, ...] = ()
    qzone_enabled: bool = True
    qzone_min_interval_hours: int = 4
    qzone_max_interval_hours: int = 12
    qzone_first_delay_minutes: int = 20
    qzone_reply_enabled: bool = True
    qzone_reply_first_delay_minutes: int = 15
    qzone_reply_min_interval_hours: int = 1
    qzone_reply_max_interval_hours: int = 4
    timezone: str = "Asia/Shanghai"


@dataclass(frozen=True)
class ExpressionConfig:
    """表达编排钩子配置（对应 schema.expression，v0.9.0-preview.3 起，默认开启）。

    只输出「表达意图」（是否分段、是否软化、表情意图），不内置任何 TTS/表情包渲染；
    宿主插件可注册 `on_ctm_expression(expression, decision)` 接管实际表达。

    Attributes:
        enabled: 是否启用表达编排（关闭时 TurnDecision.expression 为 None）。
    """

    enabled: bool = True


@dataclass(frozen=True)
class IntentConfig:
    """意图推理配置；当前只启用规则层（模型层后续再接）。

    Attributes:
        enabled: 总开关；关闭后不推理、不注入。
        rules_enabled: 规则层开关。
        inject: 是否注入 `[本轮意图分析]`。
        confidence_threshold: 低于它视为不明确（只给澄清建议，不切人格）。
        model_mode: off / parallel；parallel=规则未命中/低置信时并行调模型。
        provider_id: 意图模型 ID；空=沿用会话模型。
        timeout_seconds: 模型调用超时（秒）；超时回退规则。
        persona_router: 是否用意图驱动人格路由。
        persona_shadow: 影子模式（只计算建议，不实际切换）。
        min_residence_turns: 人格切换最小驻留轮数。
        relation_nudge: 是否用意图关系信号微调亲密度/张力。
        persona_mode_prompts: daily/comfort/playful/serious 四种响应模式的软约束提示词。
    """

    enabled: bool = True
    rules_enabled: bool = True
    inject: bool = True
    confidence_threshold: float = 0.5
    model_mode: str = "parallel"
    provider_id: str = ""
    timeout_seconds: float = 3.0
    persona_router: bool = True
    persona_shadow: bool = False
    min_residence_turns: int = 2
    relation_nudge: bool = True
    persona_mode_prompts: dict[str, str] = field(
        default_factory=lambda: {
            "daily": "保持自然、简洁；不主动翻旧账，不强行抒情。",
            "comfort": "先接住情绪再给建议；不要讲大道理，不要否定对方的感受。",
            "playful": "可以适度玩笑与调侃；但先确认对方此刻接得住玩笑。",
            "serious": "收敛玩笑；涉及承诺、约定、冲突时逐条确认，不臆测。",
        }
    )


@dataclass(frozen=True)
class EvlConfig:
    """表达变异层（EVL）配置；v0.9.0-preview.18 起只做分句。

    Attributes:
        enabled: 总开关。预览版默认开启。
        min_sentence_length: 触发分句的最短句长（字）。
        max_fragments: 单句最多切成几段。
        fuzzer_enabled: 是否启用时间/数量模糊。
        fuzzer_probability: 模糊触发概率（0–1）。
        filler_enabled: 是否启用句尾语气词（comfort/serious 模式始终不用）。
        filler_rate: 语气词触发概率（0–1）。
        imperfection_enabled: 受控不完美开关（默认关）。
        imperfection_probability: 不完美触发概率。
        imperfection_min_intimacy: 触发所需最低亲密度。
        typing_enabled: 是否把回复按句分成多条消息发送（预览默认开启）。
        typing_max_segments: 单条回复最多拆成几条。
        typing_min_chars: 合并短句的最小段长（字）。
        typing_max_chars: 单条消息的最大长度（字）；超过会优先在空格处切。
        typing_delay_ms: 段与段之间的发送间隔（毫秒）。
    """

    enabled: bool = True
    min_sentence_length: int = 24
    max_fragments: int = 3
    fuzzer_enabled: bool = True
    fuzzer_probability: float = 0.35
    filler_enabled: bool = True
    filler_rate: float = 0.15
    imperfection_enabled: bool = False
    imperfection_probability: float = 0.03
    imperfection_min_intimacy: float = 0.7
    typing_enabled: bool = True
    typing_max_segments: int = 3
    typing_min_chars: int = 16
    typing_max_chars: int = 40
    typing_delay_ms: int = 600


@dataclass(frozen=True)
class PersonaConfig:
    """人格动态状态层（默认开启；可在面板关闭）。"""

    enabled: bool = True
    persona_key_default: str = "default"
    inject_max_tokens: int = 120
    seed_prompt: str = "你正在通过对话逐渐形成自己的表达方式。目前还没有固定风格，请自然地回应用户。"
    native_anchor_hint: dict[str, float] = field(default_factory=dict)
    observe_only: bool = False
    rule_layer_enabled: bool = True
    async_llm_enabled: bool = True
    async_interval_turns: int = 10
    inducement_detection: bool = True
    L_min_independent_sources: int = 3
    L_min_session_spread: int = 2
    L_min_positive_ratio: float = 2.0
    L_min_time_span_days: int = 3
    correction_weight_multiplier: float = 1.5
    L_rate_limit_turns: int = 20
    L_cooldown_hours: int = 24
    L_max_delta_per_change: float = 0.1
    anchor_max_drift_per_dim: float = 0.4
    anchor_default_value: float = 0.5
    M_max_delta_per_turn: float = 0.1
    S_half_life_turns: int = 4
    proactive_followup_S_weight: float = 0.3
    proactive_followup_S_half_life_turns: int = 2
    proactive_scene_render_enabled: bool = True
    proactive_scene_max_tokens: int = 60
    proactive_followup_window_minutes: int = 30
    proactive_followup_advance_relation: bool = False
    drift_alert_enabled: bool = True
    drift_alert_interval_days: int = 7
    drift_alert_threshold: float = 1.2
    #: 夜间就寝时间决策（需要 persona.enabled=true）。
    sleep_decision_enabled: bool = True
    sleep_model_enabled: bool = True
    sleep_plan_hour: str = "20:00"
    sleep_bedtime_min: str = "21:00"
    sleep_bedtime_max: str = "03:00"
    #: 特殊日子（长期记忆有依据）允许走出正常 bedtime 范围。
    sleep_exception_enabled: bool = True


@dataclass(frozen=True)
class Config:
    """插件配置总根（对应 `_conf_schema.json` 的根对象）。

    注意：AstrBot 面板里看到的就是本对象，**没有**再套一层
    `cognitive_turn_manager:`；设计文档里的 YAML 根节点只是示意。

    Attributes:
        enabled: 插件总开关。
        db_path: SQLite 路径；相对路径相对于插件数据目录。
        timezone: 计算用时的时区名。
        topic: 话题状态机配置。
        memory: 记忆与预算配置。
        relationship: 关系状态配置。
        adapter: 适配器配置。
        injection: 注入配置。
        observability: 可观测性配置。
        character: 角色状态层配置（默认开启）。
        proactive: 主动行为钩子配置（默认开启）。
        expression: 表达编排钩子配置（默认开启）。
    """

    enabled: bool = True
    db_path: str = "ctm.sqlite3"
    timezone: str = "Asia/Shanghai"
    topic: TopicConfig = field(default_factory=TopicConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    relationship: RelationshipConfig = field(default_factory=RelationshipConfig)
    adapter: AdapterConfig = field(default_factory=AdapterConfig)
    injection: InjectionConfig = field(default_factory=InjectionConfig)
    observability: ObservabilityConfig = field(default_factory=ObservabilityConfig)
    longterm: LongTermConfig = field(default_factory=LongTermConfig)
    character: CharacterConfig = field(default_factory=CharacterConfig)
    proactive: ProactiveConfig = field(default_factory=ProactiveConfig)
    expression: ExpressionConfig = field(default_factory=ExpressionConfig)
    evl: EvlConfig = field(default_factory=EvlConfig)
    intent: IntentConfig = field(default_factory=IntentConfig)
    persona: PersonaConfig = field(default_factory=PersonaConfig)


def _group(raw: dict[str, Any], name: str) -> dict[str, Any]:
    """取一个配置分组，缺失或类型错误时返回空 dict。"""
    value = raw.get(name)
    return value if isinstance(value, dict) else {}


def _bool(group: dict[str, Any], key: str, default: bool) -> bool:
    value = group.get(key)
    return value if isinstance(value, bool) else default


def _int(group: dict[str, Any], key: str, default: int, low: int, high: int) -> int:
    value = group.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return max(low, min(high, int(value)))


def _float(
    group: dict[str, Any], key: str, default: float, low: float, high: float
) -> float:
    value = group.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return max(low, min(high, float(value)))


def _mode(group: dict[str, Any], default: str) -> str:
    """解析话题模式；非法值回退默认。"""
    value = group.get("mode")
    if not isinstance(value, str):
        return default
    value = value.strip().lower()
    return value if value in ("off", "mark", "hint", "auto") else default


def _str(group: dict[str, Any], key: str, default: str) -> str:
    value = group.get(key)
    return value.strip() if isinstance(value, str) else default


def _str_list(
    group: dict[str, Any], key: str, default: tuple[str, ...]
) -> tuple[str, ...]:
    value = group.get(key)
    if not isinstance(value, list):
        return default
    return tuple(item for item in value if isinstance(item, str))


def _normalize_weights(weights: Weights) -> Weights:
    """把权重归一化到和为 1；全 0 时回退默认。"""
    total = weights.total()
    if abs(total - 1.0) < 1e-6 or total <= 0:
        return weights
    return replace(
        weights,
        relevance=weights.relevance / total,
        salience=weights.salience / total,
        recency=weights.recency / total,
        usage=weights.usage / total,
    )


def _load_character(raw: dict[str, Any], timezone: str) -> CharacterConfig:
    """解析 `character` 分组；缺键/非法值回退默认。"""
    defaults = CharacterConfig()
    return CharacterConfig(
        enabled=_bool(raw, "enabled", defaults.enabled),
        inject=_bool(raw, "inject", defaults.inject),
        energy_decay_per_hour=_float(
            raw,
            "energy_decay_per_hour",
            defaults.energy_decay_per_hour,
            0.0,
            1.0,
        ),
        energy_sleep_recover_per_hour=_float(
            raw,
            "energy_sleep_recover_per_hour",
            defaults.energy_sleep_recover_per_hour,
            0.0,
            1.0,
        ),
        rest_recover_per_hour=_float(
            raw,
            "rest_recover_per_hour",
            defaults.rest_recover_per_hour,
            0.0,
            1.0,
        ),
        rest_duration_minutes=_int(
            raw,
            "rest_duration_minutes",
            defaults.rest_duration_minutes,
            1,
            240,
        ),
        rest_idle_after_hours=_float(
            raw,
            "rest_idle_after_hours",
            defaults.rest_idle_after_hours,
            0.0,
            24.0,
        ),
        mood_baseline=_float(
            raw, "mood_baseline", defaults.mood_baseline, 0.0, 1.0
        ),
        mood_regress_per_hour=_float(
            raw,
            "mood_regress_per_hour",
            defaults.mood_regress_per_hour,
            0.0,
            2.0,
        ),
        sleep_start=_str(raw, "sleep_start", defaults.sleep_start),
        sleep_end=_str(raw, "sleep_end", defaults.sleep_end),
        sleep_fuzz_minutes=_int(
            raw, "sleep_fuzz_minutes", defaults.sleep_fuzz_minutes, 0, 240
        ),
        late_night_energy_penalty=_float(
            raw,
            "late_night_energy_penalty",
            defaults.late_night_energy_penalty,
            0.0,
            0.5,
        ),
        max_inject_chars=_int(
            raw, "max_inject_chars", defaults.max_inject_chars, 10, 500
        ),
        timezone=timezone,
    )


#: 主动行为的候选源白名单；未知值忽略。
PROACTIVE_SOURCES = ("promise", "tension", "follow_up", "silence")


def _load_proactive(raw: dict[str, Any], timezone: str) -> ProactiveConfig:
    """解析 `proactive` 分组；缺键/非法值回退默认。"""
    defaults = ProactiveConfig()
    sources = tuple(
        item
        for item in _str_list(raw, "sources", defaults.sources)
        if item in PROACTIVE_SOURCES
    )
    return ProactiveConfig(
        enabled=_bool(raw, "enabled", defaults.enabled),
        self_send=_bool(raw, "self_send", defaults.self_send),
        quiet_hours=_str(raw, "quiet_hours", defaults.quiet_hours),
        quiet_fuzz_minutes=_int(
            raw, "quiet_fuzz_minutes", defaults.quiet_fuzz_minutes, 0, 240
        ),
        min_silence_hours=_int(
            raw, "min_silence_hours", defaults.min_silence_hours, 0, 168
        ),
        min_interval_hours=_int(
            raw, "min_interval_hours", defaults.min_interval_hours, 0, 720
        ),
        daily_cap=_int(raw, "daily_cap", defaults.daily_cap, 0, 10),
        tension_threshold=_float(
            raw,
            "tension_threshold",
            defaults.tension_threshold,
            0.0,
            1.0,
        ),
        energy_floor=_float(
            raw, "energy_floor", defaults.energy_floor, 0.0, 1.0
        ),
        confidence_threshold=_float(
            raw,
            "confidence_threshold",
            defaults.confidence_threshold,
            0.0,
            1.0,
        ),
        sources=sources or defaults.sources,
        polish_provider_id=_str(
            raw, "polish_provider_id", defaults.polish_provider_id
        ),
        callback_plugins=_str_list(
            raw, "callback_plugins", defaults.callback_plugins
        ),
        scan_interval_minutes=_int(
            raw, "scan_interval_minutes", defaults.scan_interval_minutes, 1, 1440
        ),
        allowed_platforms=_str_list(
            raw, "allowed_platforms", defaults.allowed_platforms
        ),
        qzone_enabled=_bool(raw, "qzone_enabled", defaults.qzone_enabled),
        qzone_min_interval_hours=_int(
            raw,
            "qzone_min_interval_hours",
            defaults.qzone_min_interval_hours,
            1,
            168,
        ),
        qzone_max_interval_hours=_int(
            raw,
            "qzone_max_interval_hours",
            defaults.qzone_max_interval_hours,
            1,
            336,
        ),
        qzone_first_delay_minutes=_int(
            raw,
            "qzone_first_delay_minutes",
            defaults.qzone_first_delay_minutes,
            1,
            1440,
        ),
        qzone_reply_enabled=_bool(
            raw, "qzone_reply_enabled", defaults.qzone_reply_enabled
        ),
        qzone_reply_first_delay_minutes=_int(
            raw,
            "qzone_reply_first_delay_minutes",
            defaults.qzone_reply_first_delay_minutes,
            1,
            1440,
        ),
        qzone_reply_min_interval_hours=_int(
            raw,
            "qzone_reply_min_interval_hours",
            defaults.qzone_reply_min_interval_hours,
            1,
            168,
        ),
        qzone_reply_max_interval_hours=_int(
            raw,
            "qzone_reply_max_interval_hours",
            defaults.qzone_reply_max_interval_hours,
            1,
            336,
        ),
        timezone=timezone,
    )


def _load_expression(raw: dict[str, Any]) -> ExpressionConfig:
    """解析 `expression` 分组；缺键/非法值回退默认。"""
    defaults = ExpressionConfig()
    return ExpressionConfig(
        enabled=_bool(raw, "enabled", defaults.enabled),
    )


def _load_intent(raw: dict[str, Any]) -> IntentConfig:
    """解析 `intent` 分组；缺键/非法值回退默认。"""
    defaults = IntentConfig()
    mode_prompts = dict(defaults.persona_mode_prompts)
    raw_prompts = raw.get("persona_mode_prompts")
    if isinstance(raw_prompts, dict):
        for key, fallback in defaults.persona_mode_prompts.items():
            value = str(raw_prompts.get(key) or "").strip()
            if value:
                mode_prompts[key] = value
    return IntentConfig(
        enabled=_bool(raw, "enabled", defaults.enabled),
        rules_enabled=_bool(raw, "rules_enabled", defaults.rules_enabled),
        inject=_bool(raw, "inject", defaults.inject),
        confidence_threshold=_float(
            raw,
            "confidence_threshold",
            defaults.confidence_threshold,
            0.0,
            1.0,
        ),
        model_mode=(
            _str(raw, "model_mode", defaults.model_mode)
            if _str(raw, "model_mode", defaults.model_mode)
            in ("off", "parallel", "merged")
            else defaults.model_mode
        ),
        provider_id=_str(raw, "provider_id", defaults.provider_id),
        timeout_seconds=_float(
            raw, "timeout_seconds", defaults.timeout_seconds, 1.0, 30.0
        ),
        persona_router=_bool(
            raw, "persona_router", defaults.persona_router
        ),
        persona_shadow=_bool(
            raw, "persona_shadow", defaults.persona_shadow
        ),
        min_residence_turns=_int(
            raw,
            "min_residence_turns",
            defaults.min_residence_turns,
            1,
            10,
        ),
        relation_nudge=_bool(
            raw, "relation_nudge", defaults.relation_nudge
        ),
        persona_mode_prompts=mode_prompts,
    )


def _load_evl(raw: dict[str, Any]) -> EvlConfig:
    """解析 `evl` 分组；缺键/非法值回退默认。"""
    defaults = EvlConfig()
    return EvlConfig(
        enabled=_bool(raw, "enabled", defaults.enabled),
        min_sentence_length=_int(
            raw, "min_sentence_length", defaults.min_sentence_length, 8, 200
        ),
        max_fragments=_int(raw, "max_fragments", defaults.max_fragments, 1, 8),
        fuzzer_enabled=_bool(raw, "fuzzer_enabled", defaults.fuzzer_enabled),
        fuzzer_probability=_float(
            raw, "fuzzer_probability", defaults.fuzzer_probability, 0.0, 1.0
        ),
        filler_enabled=_bool(raw, "filler_enabled", defaults.filler_enabled),
        filler_rate=_float(raw, "filler_rate", defaults.filler_rate, 0.0, 1.0),
        imperfection_enabled=_bool(
            raw, "imperfection_enabled", defaults.imperfection_enabled
        ),
        imperfection_probability=_float(
            raw,
            "imperfection_probability",
            defaults.imperfection_probability,
            0.0,
            1.0,
        ),
        imperfection_min_intimacy=_float(
            raw,
            "imperfection_min_intimacy",
            defaults.imperfection_min_intimacy,
            0.0,
            1.0,
        ),
        typing_enabled=_bool(raw, "typing_enabled", defaults.typing_enabled),
        typing_max_segments=_int(
            raw, "typing_max_segments", defaults.typing_max_segments, 1, 8
        ),
        typing_min_chars=_int(
            raw, "typing_min_chars", defaults.typing_min_chars, 4, 200
        ),
        typing_max_chars=_int(
            raw, "typing_max_chars", defaults.typing_max_chars, 8, 500
        ),
        typing_delay_ms=_int(
            raw, "typing_delay_ms", defaults.typing_delay_ms, 0, 5000
        ),
    )





def _load_topic_config(topic_raw, defaults, strategy):
    """构建话题状态机配置（保持原默认值、夹取与回退语义）。"""
    return TopicConfig(
            auto_switch_enabled=_bool(
                topic_raw, "auto_switch_enabled", defaults.topic.auto_switch_enabled
            ),
            auto_switch_strategy=strategy,
            topic_threshold=_float(
                topic_raw, "topic_threshold", defaults.topic.topic_threshold, 0.0, 1.0
            ),
            min_turns_before_switch=_int(
                topic_raw,
                "min_turns_before_switch",
                defaults.topic.min_turns_before_switch,
                1,
                100,
            ),
            switch_cooldown_seconds=_int(
                topic_raw,
                "switch_cooldown_seconds",
                defaults.topic.switch_cooldown_seconds,
                0,
                86400,
            ),
            preserve_recent_topics=_int(
                topic_raw,
                "preserve_recent_topics",
                defaults.topic.preserve_recent_topics,
                0,
                20,
            ),
            sticky_keywords=_str_list(
                topic_raw, "sticky_keywords", defaults.topic.sticky_keywords
            ),
            sticky_regex=_str_list(
                topic_raw, "sticky_regex", defaults.topic.sticky_regex
            ),
            new_intent_markers=_str_list(
                topic_raw, "new_intent_markers", defaults.topic.new_intent_markers
            ),
            mode=_mode(topic_raw, defaults.topic.mode),
            auto_threshold=_float(
                topic_raw,
                "auto_threshold",
                defaults.topic.auto_threshold,
                0.0,
                1.0,
            ),
            debug_mode=_bool(
                topic_raw, "debug_mode", defaults.topic.debug_mode
            ),
            new_conversation_notice=_bool(
                topic_raw,
                "new_conversation_notice",
                defaults.topic.new_conversation_notice,
            ),
            aggregation_enabled=_bool(
                topic_raw,
                "aggregation_enabled",
                defaults.topic.aggregation_enabled,
            ),
            aggregation_debounce_seconds=_float(
                topic_raw,
                "aggregation_debounce_seconds",
                defaults.topic.aggregation_debounce_seconds,
                0.0,
                30.0,
            ),
            aggregation_max_wait_seconds=_float(
                topic_raw,
                "aggregation_max_wait_seconds",
                defaults.topic.aggregation_max_wait_seconds,
                0.0,
                120.0,
            ),
            aggregation_adaptive_enabled=_bool(
                topic_raw,
                "aggregation_adaptive_enabled",
                defaults.topic.aggregation_adaptive_enabled,
            ),
            aggregation_adaptive_min_seconds=_float(
                topic_raw,
                "aggregation_adaptive_min_seconds",
                defaults.topic.aggregation_adaptive_min_seconds,
                0.1,
                30.0,
            ),
            aggregation_adaptive_max_seconds=_float(
                topic_raw,
                "aggregation_adaptive_max_seconds",
                defaults.topic.aggregation_adaptive_max_seconds,
                0.1,
                60.0,
            ),
            aggregation_media_window_seconds=_float(
                topic_raw,
                "aggregation_media_window_seconds",
                defaults.topic.aggregation_media_window_seconds,
                0.1,
                120.0,
            ),
            aggregation_media_max_wait_seconds=_float(
                topic_raw,
                "aggregation_media_max_wait_seconds",
                defaults.topic.aggregation_media_max_wait_seconds,
                0.1,
                600.0,
            ),
            judge_enabled=_bool(
                topic_raw, "judge_enabled", defaults.topic.judge_enabled
            ),
            judge_provider_id=_str(
                topic_raw, "judge_provider_id", defaults.topic.judge_provider_id
            ),
            judge_always_llm=_bool(
                topic_raw, "judge_always_llm", defaults.topic.judge_always_llm
            ),
            judge_sim_continue=_float(
                topic_raw,
                "judge_sim_continue",
                defaults.topic.judge_sim_continue,
                0.0,
                1.0,
            ),
            judge_sim_new_topic=_float(
                topic_raw,
                "judge_sim_new_topic",
                defaults.topic.judge_sim_new_topic,
                0.0,
                1.0,
            ),
            judge_time_gap_minutes=_int(
                topic_raw,
                "judge_time_gap_minutes",
                defaults.topic.judge_time_gap_minutes,
                1,
                10080,
            ),
            judge_min_message_length=_int(
                topic_raw,
                "judge_min_message_length",
                defaults.topic.judge_min_message_length,
                1,
                100,
            ),
            min_conversational_chars=_int(
                topic_raw,
                "min_conversational_chars",
                defaults.topic.min_conversational_chars,
                1,
                20,
            ),
            judge_short_message_length=_int(
                topic_raw,
                "judge_short_message_length",
                defaults.topic.judge_short_message_length,
                1,
                200,
            ),
            judge_history_turns=_int(
                topic_raw,
                "judge_history_turns",
                defaults.topic.judge_history_turns,
                0,
                20,
            ),
            judge_include_assistant_reply=_bool(
                topic_raw,
                "judge_include_assistant_reply",
                defaults.topic.judge_include_assistant_reply,
            ),
            judge_max_checks_per_hour=_int(
                topic_raw,
                "judge_max_checks_per_hour",
                defaults.topic.judge_max_checks_per_hour,
                0,
                1000,
            ),
            judge_timeout_seconds=_float(
                topic_raw,
                "judge_timeout_seconds",
                defaults.topic.judge_timeout_seconds,
                1.0,
                120.0,
            ),
            judge_min_confidence=_float(
                topic_raw,
                "judge_min_confidence",
                defaults.topic.judge_min_confidence,
                0.0,
                1.0,
            ),
            detect_in_hook_enabled=_bool(
                topic_raw,
                "detect_in_hook_enabled",
                defaults.topic.detect_in_hook_enabled,
            ),
        )


def _load_memory_config(memory_raw, defaults, weights):
    """构建记忆与预算配置（保持原默认值、夹取与回退语义）。"""
    shared_groups = normalize_shared_sessions(memory_raw.get("shared_sessions"))
    raw_ids = memory_raw.get("shared_session_ids")
    if isinstance(raw_ids, str):
        try:
            raw_ids = json.loads(raw_ids or "[]")
        except (ValueError, TypeError):
            raw_ids = [raw_ids]
    if isinstance(raw_ids, (list, tuple)):
        ids = [str(item).strip() for item in raw_ids if str(item).strip()]
        if ids:
            alias = str(memory_raw.get("shared_session_alias") or "me").strip() or "me"
            merged = list(shared_groups.get(alias, []))
            for sid in ids:
                if sid not in merged:
                    merged.append(sid)
            shared_groups[alias] = merged
    return MemoryConfig(
            injection_budget_tokens=_int(
                memory_raw,
                "injection_budget_tokens",
                defaults.memory.injection_budget_tokens,
                100,
                8000,
            ),
            summary_limit=_int(
                memory_raw, "summary_limit", defaults.memory.summary_limit, 0, 20
            ),
            assertion_limit=_int(
                memory_raw, "assertion_limit", defaults.memory.assertion_limit, 0, 20
            ),
            episode_limit=_int(
                memory_raw, "episode_limit", defaults.memory.episode_limit, 0, 20
            ),
            recency_half_life_days=_float(
                memory_raw,
                "recency_half_life_days",
                defaults.memory.recency_half_life_days,
                1.0,
                3650.0,
            ),
            weights=weights,
            assertion_confidence_threshold=_float(
                memory_raw,
                "assertion_confidence_threshold",
                defaults.memory.assertion_confidence_threshold,
                0.0,
                1.0,
            ),
            episode_salience_threshold=_float(
                memory_raw,
                "episode_salience_threshold",
                defaults.memory.episode_salience_threshold,
                0.0,
                1.0,
            ),
            shared_sessions=shared_groups,
        )


def _load_relationship_config(relationship_raw, defaults):
    """构建关系状态配置（保持原默认值、夹取与回退语义）。"""
    return RelationshipConfig(
            enabled=_bool(
                relationship_raw, "enabled", defaults.relationship.enabled
            ),
            intimacy_decay_per_day=_float(
                relationship_raw,
                "intimacy_decay_per_day",
                defaults.relationship.intimacy_decay_per_day,
                0.0,
                1.0,
            ),
            tension_decay_per_turn=_float(
                relationship_raw,
                "tension_decay_per_turn",
                defaults.relationship.tension_decay_per_turn,
                0.0,
                1.0,
            ),
            promise_detection_enabled=_bool(
                relationship_raw,
                "promise_detection_enabled",
                defaults.relationship.promise_detection_enabled,
            ),
        )


def _load_adapter_config(adapter_raw, defaults, backend):
    """构建存储适配器配置（保持原默认值、夹取与回退语义）。"""
    return AdapterConfig(
            backend=backend,
            fallback_sqlite=_bool(
                adapter_raw, "fallback_sqlite", defaults.adapter.fallback_sqlite
            ),
            fallback_markdown=_bool(
                adapter_raw, "fallback_markdown", defaults.adapter.fallback_markdown
            ),
        )


def _load_injection_config(injection_raw, defaults):
    """构建注入策略配置（保持原默认值、夹取与回退语义）。"""
    return InjectionConfig(
            include_meta=_bool(
                injection_raw, "include_meta", defaults.injection.include_meta
            ),
            soft_boundary_once=_bool(
                injection_raw,
                "soft_boundary_once",
                defaults.injection.soft_boundary_once,
            ),
            max_prompt_growth_ratio=_float(
                injection_raw,
                "max_prompt_growth_ratio",
                defaults.injection.max_prompt_growth_ratio,
                0.0,
                1.0,
            ),
        )


def _load_observability_config(observability_raw, defaults):
    """构建可观测性配置（保持原默认值、夹取与回退语义）。"""
    return ObservabilityConfig(
            log_decisions=_bool(
                observability_raw, "log_decisions", defaults.observability.log_decisions
            ),
            log_dropped_items=_bool(
                observability_raw,
                "log_dropped_items",
                defaults.observability.log_dropped_items,
            ),
            log_level=_str(
                observability_raw, "log_level", defaults.observability.log_level
            ),
            log_redact=_bool(
                observability_raw, "log_redact", defaults.observability.log_redact
            ),
        )

def _load_persona(raw: dict[str, Any]) -> PersonaConfig:
    """解析 persona 分组（嵌套键按 v1.1 文档；缺省全部回退默认）。"""
    d = PersonaConfig()
    extract = _group(raw, "extract")
    evolve = _group(raw, "evolve")
    proactive = _group(raw, "proactive")
    drift = _group(raw, "drift_alert")
    anchor_raw = raw.get("native_anchor_hint")
    anchor: dict[str, float] = {}
    if isinstance(anchor_raw, str):
        try:
            import json as _json

            anchor_raw = _json.loads(anchor_raw or "{}")
        except (ValueError, TypeError):
            anchor_raw = {}
    if isinstance(anchor_raw, dict):
        for key, value in anchor_raw.items():
            try:
                anchor[str(key)] = max(0.0, min(1.0, float(value)))
            except (TypeError, ValueError):
                continue
    return PersonaConfig(
        enabled=_bool(raw, "enabled", d.enabled),
        persona_key_default=_str(raw, "persona_key_default", d.persona_key_default) or d.persona_key_default,
        inject_max_tokens=_int(raw, "inject_max_tokens", d.inject_max_tokens, 20, 600),
        seed_prompt=_str(raw, "seed_prompt", d.seed_prompt) or d.seed_prompt,
        native_anchor_hint=anchor,
        observe_only=_bool(raw, "observe_only", d.observe_only),
        rule_layer_enabled=_bool(extract, "rule_layer_enabled", d.rule_layer_enabled),
        async_llm_enabled=_bool(extract, "async_llm_enabled", d.async_llm_enabled),
        async_interval_turns=_int(extract, "async_interval_turns", d.async_interval_turns, 1, 100),
        inducement_detection=_bool(extract, "inducement_detection", d.inducement_detection),
        L_min_independent_sources=_int(evolve, "L_min_independent_sources", d.L_min_independent_sources, 1, 20),
        L_min_session_spread=_int(evolve, "L_min_session_spread", d.L_min_session_spread, 1, 20),
        L_min_positive_ratio=_float(evolve, "L_min_positive_ratio", d.L_min_positive_ratio, 0.0, 20.0),
        L_min_time_span_days=_int(evolve, "L_min_time_span_days", d.L_min_time_span_days, 0, 365),
        correction_weight_multiplier=_float(evolve, "correction_weight_multiplier", d.correction_weight_multiplier, 0.0, 10.0),
        L_rate_limit_turns=_int(evolve, "L_rate_limit_turns", d.L_rate_limit_turns, 1, 1000),
        L_cooldown_hours=_int(evolve, "L_cooldown_hours", d.L_cooldown_hours, 0, 720),
        L_max_delta_per_change=_float(evolve, "L_max_delta_per_change", d.L_max_delta_per_change, 0.0, 1.0),
        anchor_max_drift_per_dim=_float(evolve, "anchor_max_drift_per_dim", d.anchor_max_drift_per_dim, 0.0, 1.0),
        anchor_default_value=_float(evolve, "anchor_default_value", d.anchor_default_value, 0.0, 1.0),
        M_max_delta_per_turn=_float(evolve, "M_max_delta_per_turn", d.M_max_delta_per_turn, 0.0, 1.0),
        S_half_life_turns=_int(evolve, "S_half_life_turns", d.S_half_life_turns, 1, 20),
        proactive_followup_S_weight=_float(evolve, "proactive_followup_S_weight", d.proactive_followup_S_weight, 0.0, 1.0),
        proactive_followup_S_half_life_turns=_int(evolve, "proactive_followup_S_half_life_turns", d.proactive_followup_S_half_life_turns, 1, 20),
        proactive_scene_render_enabled=_bool(proactive, "scene_render_enabled", d.proactive_scene_render_enabled),
        proactive_scene_max_tokens=_int(proactive, "scene_max_tokens", d.proactive_scene_max_tokens, 10, 400),
        proactive_followup_window_minutes=_int(proactive, "followup_window_minutes", d.proactive_followup_window_minutes, 1, 240),
        proactive_followup_advance_relation=_bool(proactive, "followup_advance_relation", d.proactive_followup_advance_relation),
        drift_alert_enabled=_bool(drift, "enabled", d.drift_alert_enabled),
        drift_alert_interval_days=_int(drift, "interval_days", d.drift_alert_interval_days, 1, 90),
        drift_alert_threshold=_float(drift, "threshold", d.drift_alert_threshold, 0.0, 10.0),
        sleep_decision_enabled=_bool(raw, "sleep_decision_enabled", d.sleep_decision_enabled),
        sleep_model_enabled=_bool(raw, "sleep_model_enabled", d.sleep_model_enabled),
        sleep_plan_hour=_str(raw, "sleep_plan_hour", d.sleep_plan_hour) or d.sleep_plan_hour,
        sleep_bedtime_min=_str(raw, "sleep_bedtime_min", d.sleep_bedtime_min) or d.sleep_bedtime_min,
        sleep_bedtime_max=_str(raw, "sleep_bedtime_max", d.sleep_bedtime_max) or d.sleep_bedtime_max,
        sleep_exception_enabled=_bool(raw, "sleep_exception_enabled", d.sleep_exception_enabled),
    )


def load_config(raw: dict[str, Any] | None) -> Config:
    """把 AstrBot 传入的原始配置解析成 `Config`。

    Args:
        raw: 插件配置对象（通常是 `AstrBotConfig`，dict 子类）；None 视为空配置。

    Returns:
        解析后的配置快照。非法字段回退默认值，不抛异常。

    Raises:
        None: 按约定，配置错误只记日志。

    TODO(v0.1):
        1. 读取嵌套分组（basic / topic / memory / ...），未知分组忽略并记 WARN；
        2. 逐项类型强制转换（float/int/bool/list），list 转 tuple 以保持不可变，越界夹到合法区间；
        3. 权重和不为 1 时归一化并记 WARN；
        4. `auto_switch_strategy` 不在 {off, soft, hard} 时回退 soft；
        5. 返回不可变 `Config` 快照。
    """
    raw = raw if isinstance(raw, dict) else {}
    basic = _group(raw, "basic")
    topic_raw = _group(raw, "topic")
    memory_raw = _group(raw, "memory")
    relationship_raw = _group(raw, "relationship")
    adapter_raw = _group(raw, "adapter")
    injection_raw = _group(raw, "injection")
    observability_raw = _group(raw, "observability")
    evl_raw = _group(raw, "evl")
    intent_raw = _group(raw, "intent")

    defaults = Config()
    strategy = _str(topic_raw, "auto_switch_strategy", STRATEGY_SOFT)
    if strategy not in (STRATEGY_OFF, STRATEGY_SOFT, STRATEGY_HARD):
        strategy = STRATEGY_SOFT

    weights = _normalize_weights(
        Weights(
            relevance=_float(memory_raw, "w_relevance", 0.45, 0.0, 1.0),
            salience=_float(memory_raw, "w_salience", 0.35, 0.0, 1.0),
            recency=_float(memory_raw, "w_recency", 0.15, 0.0, 1.0),
            usage=_float(memory_raw, "w_usage", 0.05, 0.0, 1.0),
        )
    )

    backend = _str(adapter_raw, "backend", BACKEND_SQLITE)
    if backend not in (
        BACKEND_SQLITE,
        BACKEND_LIVING_MEMORY,
        BACKEND_MEMORY_COMPANION,
    ):
        backend = BACKEND_SQLITE

    tz_name = _str(basic, "timezone", defaults.timezone) or defaults.timezone

    cfg = Config(
        enabled=_bool(basic, "enabled", defaults.enabled),
        db_path=_str(basic, "db_path", defaults.db_path) or defaults.db_path,
        timezone=tz_name,
        topic=_load_topic_config(topic_raw, defaults, strategy),
        memory=_load_memory_config(memory_raw, defaults, weights),
        relationship=_load_relationship_config(relationship_raw, defaults),
        adapter=_load_adapter_config(adapter_raw, defaults, backend),
        injection=_load_injection_config(injection_raw, defaults),
        observability=_load_observability_config(observability_raw, defaults),
        longterm=LongTermConfig.from_dict(_group(raw, "longterm")),
        character=_load_character(_group(raw, "character"), tz_name),
        proactive=_load_proactive(_group(raw, "proactive"), tz_name),
        expression=_load_expression(_group(raw, "expression")),
        evl=_load_evl(evl_raw),
        intent=_load_intent(intent_raw),
        persona=_load_persona(_group(raw, "persona")),
    )
    # 仅当两项都还是旧默认值时自动升级到 30/15；面板里改过任一项就不动。
    new_defaults = TopicConfig()
    if (
        cfg.topic.aggregation_max_wait_seconds == LEGACY_AGGREGATION_MAX_WAIT
        and cfg.topic.aggregation_adaptive_max_seconds
        == LEGACY_AGGREGATION_ADAPTIVE_MAX
    ):
        cfg = replace(
            cfg,
            topic=replace(
                cfg.topic,
                aggregation_max_wait_seconds=(
                    new_defaults.aggregation_max_wait_seconds
                ),
                aggregation_adaptive_max_seconds=(
                    new_defaults.aggregation_adaptive_max_seconds
                ),
            ),
        )
    return cfg
