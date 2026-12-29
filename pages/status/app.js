// 与你的记忆相伴 · 同行空间（运行状态页）
//
// 只通过插件页面 bridge 访问后端（不做相对路径 fetch，Dashboard 会注入资源令牌）。
// 所有渲染用 textContent，记忆正文不拼进 innerHTML。

const bridge = window.AstrBotPluginPage || window.AstrBotPluginView;
const POLL_MS = 5000;
const LIMIT = 20;

const $ = (id) => document.getElementById(id);
const el = {
  dot: $("dot"),
  live: $("live-state"),
  fatal: $("fatal"),
  auto: $("auto"),
  refresh: $("refresh"),
  entries: $("c-entries"),
  turns: $("c-turns"),
  decisions: $("c-decisions"),
  tokens: $("c-tokens"),
  dropped: $("c-dropped"),
  skips: $("c-skips"),
  nod: $("c-nod"),
  lt: $("c-lt"),
  active: $("c-active"),
  topics: $("c-topics"),
  sessions: $("c-sessions"),
  config: $("config"),
  character: $("character"),
  activeRows: $("active-rows"),
  activeEmpty: $("active-empty"),
  activeCount: $("active-count"),
  turnRows: $("turn-rows"),
  turnEmpty: $("turn-empty"),
  topicRows: $("topic-rows"),
  topicEmpty: $("topic-empty"),
  memoryRows: $("memory-rows"),
  memoryEmpty: $("memory-empty"),
  health: $("health"),
  strategySummary: $("strategy-summary"),
  strategyRows: $("strategy-rows"),
  strategyEmpty: $("strategy-empty"),
  scSummary: $("selfcheck-summary"),
  scBanner: $("selfcheck-banner"),
  scList: $("selfcheck-list"),
};

let timer = null;

function setFatal(text) {
  el.fatal.hidden = false;
  el.fatal.textContent = text;
  el.dot.className = "dot bad";
}

function clearFatal() {
  el.fatal.hidden = true;
  el.dot.className = "dot ok";
}

function int(value) {
  const n = Number(value);
  return Number.isFinite(n) ? String(Math.round(n)) : "–";
}

function fmtTime(seconds) {
  const n = Number(seconds);
  if (!Number.isFinite(n) || n <= 0) return "–";
  const d = new Date(n * 1000);
  return d.toLocaleString("zh-CN", { hour12: false });
}

function shortSession(value) {
  const text = String(value || "");
  const parts = text.split(":");
  if (parts.length >= 3) return `${parts[0]}:${parts.slice(2).join(":")}`;
  return text || "–";
}

function cell(text, className) {
  const td = document.createElement("td");
  td.textContent = text;
  if (className) td.className = className;
  return td;
}

function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

function fillDefinitionList(node, entries) {
  clear(node);
  for (const [key, value] of entries) {
    const dt = document.createElement("dt");
    dt.textContent = key;
    const dd = document.createElement("dd");
    dd.textContent = value;
    node.append(dt, dd);
  }
}

function toggleEmpty(emptyNode, hasRows) {
  emptyNode.hidden = hasRows;
}

function renderOverview(data) {
  const diag = data.diag || {};
  el.entries.textContent = int(diag.entries);
  el.turns.textContent = int(diag.turns);
  el.decisions.textContent = int(diag.decisions);
  el.tokens.textContent = int(diag.injected_tokens);
  el.dropped.textContent = int(diag.dropped_items);
  el.skips.textContent = int(diag.skips);
  el.nod.textContent = `无决策 ${int(diag.no_decision)}`;
  el.lt.textContent = int((data.longterm || {}).items || 0);
  const rounds = ((data.aggregation || {}).active || []).length;
  el.active.textContent = int(rounds);
  const tables = data.tables || {};
  el.topics.textContent = int(tables.topics);
  el.sessions.textContent = `会话 ${int(tables.sessions)}`;

  const topic = data.topic || {};
  const agg = data.aggregation || {};
  const budget = data.budget || {};
  fillDefinitionList(el.config, [
    ["运行模式", `${topic.mode || "hint"}${topic.debug_mode ? "（调试空跑）" : ""}`],
    ["自动切换阈值", String(topic.auto_threshold ?? "–") + (topic.new_conversation_notice ? "（切换时提示）" : "")],
    ["话题策略", `${topic.strategy}（阈值 ${topic.threshold}，最少 ${topic.min_turns} 轮，冷却 ${topic.cooldown_seconds}s）`],
    ["话题判定", topic.judge_enabled
      ? `开启；模型：${topic.judge_provider_id}；新话题门槛 ${topic.judge_min_confidence}；每小时上限 ${topic.judge_max_checks_per_hour}`
      : "关闭（仅启发式）"],
    ["请求钩子兜底", topic.detect_in_hook ? "开启" : "关闭"],
    ["消息聚合", agg.enabled
      ? `开启；基础 ${agg.debounce_seconds}s，总上限 ${agg.max_wait_seconds}s，`
        + `媒体轮 ${agg.media_window_seconds ?? 20}s，已并 ${int(agg.followers || 0)} 条`
      : "关闭"],
    ["注入预算", `${budget.injection_tokens} tokens（摘要 ${budget.summary_limit} / 断言 ${budget.assertion_limit} / 情节 ${budget.episode_limit}）`],
    ["Prompt 增幅上限", `${Math.round((budget.max_prompt_growth_ratio || 0) * 100)}%`],
  ]);

  renderActive(agg.active || []);
  renderSelfcheck(data.selfcheck || {});
}

const LEVEL_TAGS = { ok: "OK", info: "提示", warn: "警告", error: "阻断" };

function renderSelfcheck(sc) {
  const items = sc.items || [];
  clear(el.scList);
  for (const item of items) {
    const li = document.createElement("li");
    li.className = String(item.level || "info");
    const tag = document.createElement("span");
    tag.className = "tag";
    tag.textContent = LEVEL_TAGS[item.level] || "?";
    const main = document.createElement("div");
    main.className = "check-main";
    const title = document.createElement("div");
    title.className = "check-title";
    title.textContent = item.title || item.id || "";
    const detail = document.createElement("div");
    detail.className = "check-detail";
    detail.textContent = item.detail || "";
    main.append(title, detail);
    if (item.fix) {
      const fix = document.createElement("div");
      fix.className = "check-fix";
      fix.textContent = `→ ${item.fix}`;
      main.appendChild(fix);
    }
    li.append(tag, main);
    el.scList.appendChild(li);
  }

  const summary = sc.summary || {};
  el.scSummary.textContent = items.length
    ? `阻断 ${summary.error || 0} / 警告 ${summary.warn || 0} / 正常 ${summary.ok || 0}`
    : "无数据";

  const errors = items.filter((item) => item.level === "error");
  const warns = items.filter((item) => item.level === "warn");
  const NL = String.fromCharCode(10);
  if (errors.length) {
    el.scBanner.hidden = false;
    el.scBanner.className = "banner bad";
    el.scBanner.textContent =
      "发现 " + errors.length + " 个阻断项，插件当前不会生效：" + NL +
      errors.map((item) => "· " + item.title + "：" + item.detail).join(NL);
  } else if (warns.length) {
    el.scBanner.hidden = false;
    el.scBanner.className = "banner warn";
    el.scBanner.textContent =
      "有 " + warns.length + " 个警告：" + NL +
      warns.map((item) => "· " + item.title + "：" + item.detail).join(NL);
  } else {
    el.scBanner.hidden = false;
    el.scBanner.className = "banner good";
    el.scBanner.textContent = "链路正常：消息入口、handler 绑定、白名单与数据库都通过。";
  }
}

function renderActive(rows) {
  clear(el.activeRows);
  for (const row of rows) {
    const tr = document.createElement("tr");
    tr.append(
      cell(shortSession(row.session)),
      cell(row.sender || "–"),
      cell(int(row.items)),
      cell(`${Number(row.age_seconds || 0).toFixed(1)}s`),
      cell(`${Number(row.window_seconds || 0).toFixed(1)}s`)
    );
    el.activeRows.appendChild(tr);
  }
  el.activeCount.textContent = rows.length ? `${rows.length} 轮` : "";
  toggleEmpty(el.activeEmpty, rows.length > 0);
}

function renderTurns(items) {
  clear(el.turnRows);
  for (const row of items) {
    const tr = document.createElement("tr");
    tr.append(
      cell(fmtTime(row.at)),
      cell(shortSession(row.session)),
      cell(row.action || "–"),
      cell(row.persona || "–"),
      cell(int(row.tokens)),
      cell(int(row.dropped))
    );
    el.turnRows.appendChild(tr);
  }
  toggleEmpty(el.turnEmpty, items.length > 0);
}

function renderTopics(items) {
  clear(el.topicRows);
  for (const row of items) {
    const tr = document.createElement("tr");
    tr.append(
      cell(fmtTime(row.at)),
      cell(shortSession(row.session)),
      cell(row.title || "–"),
      cell(row.status || "–")
    );
    el.topicRows.appendChild(tr);
  }
  toggleEmpty(el.topicEmpty, items.length > 0);
}

function renderMemories(data) {
  clear(el.memoryRows);
  const items = data.items || [];
  for (const row of items) {
    const tr = document.createElement("tr");
    const content = row.slot_key ? `${row.slot_key}: ${row.content}` : row.content;
    tr.append(
      cell(fmtTime(row.at)),
      cell(row.scope || "–"),
      cell(row.kind || "–"),
      cell(content || "–", "wrap"),
      cell(String(row.importance ?? "–"))
    );
    const actions = document.createElement("td");
    actions.className = "actions";
    if (row.id) {
      const staleBtn = document.createElement("button");
      staleBtn.type = "button";
      staleBtn.className = "link";
      staleBtn.textContent = "标过期";
      staleBtn.addEventListener("click", () =>
        writeAction("longterm/stale", { id: row.id }, "已标为过期（不再注入）")
      );
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "link danger";
      delBtn.textContent = "删除";
      delBtn.addEventListener("click", () => {
        if (!window.confirm("确定删除这条长期记忆？删除后不可恢复。")) return;
        writeAction("longterm/delete", { id: row.id }, "已删除");
      });
      actions.append(staleBtn, delBtn);
    }
    tr.append(actions);
    el.memoryRows.appendChild(tr);
  }
  if (data.enabled === false) {
    el.memoryEmpty.textContent = "长期记忆未启用";
  }
  toggleEmpty(el.memoryEmpty, items.length > 0);
}

function renderStrategies(data, relation) {
  const sources = data.sources || {};
  const verdicts = data.verdicts || {};
  const buckets = data.similarity_buckets || [];
  const audit = data.override_audit || [];
  const series = (relation && relation.items) || [];
  const latest = series.length ? series[series.length - 1] : null;
  const sourceText = Object.entries(sources)
    .map(([key, value]) => `${key}:${value}`)
    .join(" / ") || "无";
  const verdictText = Object.entries(verdicts)
    .map(([key, value]) => `${key}:${value}`)
    .join(" / ") || "无";
  const bucketText = buckets
    .map((bucket) => `${bucket.label} ${bucket.count}`)
    .join(" / ") || "无";
  fillDefinitionList(el.strategySummary, [
    ["决策样本", int(data.total)],
    ["判定来源", sourceText],
    ["判定结论", verdictText],
    ["相似度分桶", bucketText],
    [
      "关系张力",
      latest
        ? `${Number(latest.tension).toFixed(2)}（亲密度 ${Number(latest.intimacy).toFixed(2)}，${fmtTime(latest.at)}）`
        : "暂无",
    ],
    ["覆盖审计", audit.length ? `${audit.length} 条` : "无"],
  ]);
  clear(el.strategyRows);
  for (const row of data.recent || []) {
    const tr = document.createElement("tr");
    const expr = row.expression
      ? `${row.expression.emoji_intent || "无表情"}${row.expression.soften ? " / 软化" : ""}${row.expression.segment ? " / 分段" : ""}`
      : "–";
    tr.append(
      cell(fmtTime(row.at)),
      cell(shortSession(row.session)),
      cell(row.action || "–"),
      cell(`${row.verdict || "–"}（${row.persona || "–"}）`),
      cell(row.source || "–"),
      cell(String(row.similarity ?? "–")),
      cell(row.reason || expr, "wrap")
    );
    el.strategyRows.appendChild(tr);
  }
  toggleEmpty(el.strategyEmpty, (data.recent || []).length > 0);
}

async function writeAction(name, body, okText) {
  try {
    await apiPost(name, body);
    el.live.textContent = okText || "已更新";
    await loadAll();
  } catch (error) {
    setFatal(`操作失败：${error && error.message ? error.message : error}`);
  }
}

function renderCharacter(data) {
  const moodCn = { sad: "难过", low: "低落", calm: "平静", relaxed: "轻松", happy: "开心", excited: "兴奋" };
  const healthCn = { healthy: "健康", tired: "略疲惫", uncomfortable: "不适", sick: "生病", weak: "虚弱" };
  const items = data.items || [];
  if (!items.length) {
    fillDefinitionList(el.character, [["状态", data.enabled === false ? "角色状态层未启用" : "还没有角色状态，聊几句后开始生长"]]);
    return;
  }
  const entries = [];
  for (const item of items) {
    const moodLabel = moodCn[item.mood_state] || item.mood_state || "";
    const healthLabel = healthCn[item.health_state] || item.health_state || "";
    entries.push(["persona", String(item.persona_key || "default")]);
    entries.push(["精力", `${Number(item.energy || 0).toFixed(2)}`]);
    entries.push(["心情", `${Number(item.mood || 0).toFixed(2)}（${moodLabel}）`]);
    entries.push(["健康", `${Number(item.health ?? 1).toFixed(2)}（${healthLabel}）`]);
    entries.push(["时段", String(item.time_context || "–")]);
    entries.push(["最近演进", (item.reasons || []).join("；") || "（无）"]);
  }
  fillDefinitionList(el.character, entries);
}

function renderHealth(data) {
  const db = data.db || {};
  const lt = data.longterm || {};
  fillDefinitionList(el.health, [
    ["数据库", db.ok ? `正常（${(db.size_bytes / 1024).toFixed(1)} KB，${db.tables} 张表）` : `异常：${db.error || "未知"}`],
    ["数据库路径", db.path || "–"],
    ["归档队列", `${int(data.archive_queue)} 条`],
    ["聚合进行中", `${int(data.aggregation_active)} 轮`],
    ["长期记忆", lt.enabled ? `启用，${int(lt.items)} 条` : "未启用"],
  ]);
}

async function apiGet(name, params) {
  if (!bridge || typeof bridge.apiGet !== "function") {
    throw new Error("页面 bridge 不可用（请从 AstrBot 插件页打开）");
  }
  return bridge.apiGet(name, params);
}

async function apiPost(name, body) {
  if (!bridge || typeof bridge.apiPost !== "function") {
    throw new Error("页面 bridge 不支持写操作（请从 AstrBot 插件页打开）");
  }
  return bridge.apiPost(name, body || {});
}

async function loadAll() {
  if (!bridge) {
    setFatal("未检测到插件页面 bridge：请从 AstrBot 的插件详情页打开本页面。");
    return;
  }
  try {
    const [overview, turns, topics, memories, health, strategies, relation, character] =
      await Promise.all([
        apiGet("overview"),
        apiGet("turns", { limit: LIMIT }),
        apiGet("topics", { limit: LIMIT }),
        apiGet("memories", { limit: LIMIT }),
        apiGet("health"),
        apiGet("strategies"),
        apiGet("relation", { limit: 60 }),
        apiGet("character").catch(() => ({ enabled: false, items: [] })),
      ]);
    renderOverview(overview);
    renderCharacter(character);
    renderTurns(turns.items || []);
    renderTopics(topics.items || []);
    renderMemories(memories);
    renderHealth(health);
    renderStrategies(strategies, relation);
    clearFatal();
    el.live.textContent = `已更新 ${new Date().toLocaleTimeString("zh-CN", { hour12: false })}`;
  } catch (error) {
    setFatal(`读取失败：${error && error.message ? error.message : error}`);
    el.live.textContent = "读取失败";
  }
}

function schedule() {
  if (timer) {
    clearInterval(timer);
    timer = null;
  }
  if (el.auto.checked) {
    timer = setInterval(loadAll, POLL_MS);
  }
}

el.refresh.addEventListener("click", loadAll);
el.auto.addEventListener("change", schedule);

loadAll();
schedule();
