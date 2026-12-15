// 与你的记忆相伴 · 登录 / 首次引导（服务端账户版）
//
// 账户与会话保存在插件 SQLite（local_accounts / auth_sessions），
// 浏览器只持有 HttpOnly 的会话 Cookie。换浏览器、换手机都能用同一套用户名密码登录。
// 页面所在 AstrBot 面板本身仍需登录（外层鉴权）；这里保护的是"记忆空间"的第二道门。

(() => {
  "use strict";

  const API_BASE = "/api/v1/plugins/extensions/astrbot_plugin_ctm";
  // 页面在 AstrBot 面板 iframe 里时优先走官方 bridge（自带面板鉴权）；
  // 独立打开/本地调试时才退回 fetch。bridge 不透传 Set-Cookie，所以会话
  // token 同时放在响应 JSON 里，前端存 localStorage 并随请求带上。
  const bridge = window.AstrBotPluginPage || window.AstrBotPluginView;
  const TOKEN_KEY = "ctm.session.token";
  const $ = (id) => document.getElementById(id);
  const root = document.documentElement;

  const bootMessage = $("boot-message");
  const onboardingCard = $("onboard-card");
  const loginCard = $("login-card");
  const authedCard = $("authed-card");

  const loginForm = $("login-form");
  const identity = $("identity");
  const password = $("password");
  const identityField = document.querySelector('[data-field="identity"]');
  const passwordField = document.querySelector('[data-field="password"]');
  const identityError = $("identity-error");
  const passwordError = $("password-error");
  const reveal = $("reveal");
  const submit = $("submit");
  const status = $("status");
  const submitLabel = submit.querySelector(".submit-label");
  const spinner = submit.querySelector(".spinner");

  const createForm = $("create-form");
  const newUsername = $("new-username");
  const newPassword = $("new-password");
  const confirmPassword = $("confirm-password");
  const usernameField = document.querySelector('[data-field="username"]');
  const newPasswordField = document.querySelector('[data-field="new-password"]');
  const confirmField = document.querySelector('[data-field="confirm"]');
  const usernameError = $("username-error");
  const newPasswordError = $("new-password-error");
  const confirmError = $("confirm-error");
  const createStatus = $("create-status");
  const createSubmit = $("create-submit");
  const createLabel = createSubmit.querySelector(".submit-label");
  const createSpinner = createSubmit.querySelector(".spinner");
  const onboardNext = $("onboard-next");
  const onboardBack = $("onboard-back");
  const onboardSkip = $("onboard-skip");
  const onboardLogin = $("onboard-login");
  const stepNodes = Array.from(document.querySelectorAll(".onboard-step"));
  const dotNodes = Array.from(document.querySelectorAll("[data-step-dot]"));
  const revealNew = $("reveal-new");
  const authedName = $("authed-name");
  const authedStatus = $("authed-status");
  const enterSpace = $("enter-space");
  const logout = $("logout");
  const startWrap = $("start-wrap");
  const spaceStats = $("space-stats");
  const spaceMemories = $("space-memories");
  const summaryRefresh = $("summary-refresh");
  const consoleEl = $("console");
  const consoleNav = $("console-nav");
  const consoleTitle = $("console-title");
  const consoleBody = $("console-body");
  const consoleStatus = $("console-status");
  const consoleUser = $("console-user");
  const consoleRefresh = $("console-refresh");
  const consoleBack = $("console-back");
  const consoleLogout = $("console-logout");
  let activeTab = "overview";

  let state = { registered: false, authenticated: false, username: "" };
  let busy = false;

  // ------------------------------------------------------------------ API
  function readToken() {
    try {
      return localStorage.getItem(TOKEN_KEY) || "";
    } catch (error) {
      return "";
    }
  }

  function saveToken(token) {
    try {
      localStorage.setItem(TOKEN_KEY, token || "");
    } catch (error) {
      // 隐私模式下可能禁止存储；本次会话仍可继续使用返回值。
    }
  }

  function clearToken() {
    try {
      localStorage.removeItem(TOKEN_KEY);
    } catch (error) {
      // 忽略
    }
  }

  function unwrap(payload) {
    if (
      payload &&
      typeof payload === "object" &&
      "status" in payload &&
      "data" in payload
    ) {
      return payload.data || {};
    }
    return payload || {};
  }

  async function api(path, { method = "GET", body = null, params = null } = {}) {
    const endpoint = path.replace(/^\/+/, "");
    if (bridge && typeof bridge.apiGet === "function") {
      try {
        if (method === "GET") {
          return unwrap(await bridge.apiGet(endpoint, params || undefined));
        }
        return unwrap(await bridge.apiPost(endpoint, body || {}));
      } catch (bridgeError) {
        console.error("CTM bridge request failed, fallback to fetch:", bridgeError);
      }
    }
    let url = `${API_BASE}${path}`;
    if (params && Object.keys(params).length) {
      const query = new URLSearchParams();
      Object.entries(params).forEach(([key, value]) => {
        if (value !== null && value !== undefined) query.set(key, value);
      });
      url += `?${query.toString()}`;
    }
    const response = await fetch(url, {
      method,
      credentials: "same-origin",
      headers: body ? { "Content-Type": "application/json" } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
    let data = null;
    try {
      data = await response.json();
    } catch (error) {
      data = null;
    }
    if (!response.ok) {
      const message =
        (data && (data.message || data.detail)) || `请求失败（HTTP ${response.status}）`;
      const error = new Error(message);
      error.code = data && data.data && data.data.code ? data.data.code : "";
      error.status = response.status;
      throw error;
    }
    return data || {};
  }

  // ------------------------------------------------------------------ 视图
  function showView(view) {
    root.dataset.view = view;
  }

  function showBootError(message) {
    showView("boot");
    if (bootMessage) {
      bootMessage.textContent =
        message ||
        "无法连接插件后端。请从 AstrBot 面板的「插件 → 与你的记忆相伴 → 页面」打开本页。";
      bootMessage.classList.add("bad");
    }
    const spin = document.querySelector(".boot-spinner");
    if (spin) spin.hidden = true;
  }

  function showLogin({ prefill = "", message = "", kind = "" } = {}) {
    showView("login");
    startWrap.hidden = Boolean(state.registered);
    if (prefill) identity.value = prefill;
    setStatus(status, message, kind);
    if (prefill) {
      password.value = "";
      password.focus();
    }
  }

  function showOnboarding(step = 1) {
    showView("onboard");
    goStep(step);
  }

  function showAuthed(username, { message = "" } = {}) {
    state.authenticated = true;
    state.username = username || state.username;
    showView("authed");
    authedName.textContent = state.username || "–";
    setStatus(authedStatus, message, message ? "ok" : "");
  }

  function goStep(step) {
    stepNodes.forEach((node) => {
      node.hidden = Number(node.dataset.step) !== Number(step);
    });
    dotNodes.forEach((dot) => {
      dot.classList.toggle("is-active", Number(dot.dataset.stepDot) <= Number(step));
    });
    if (Number(step) === 1) {
      onboardNext.focus({ preventScroll: true });
    } else if (Number(step) === 2) {
      newUsername.focus({ preventScroll: true });
    } else {
      onboardLogin.focus({ preventScroll: true });
    }
  }

  // 进入「同行空间」状态页：页面 URL 形如
  //   .../#/plugin-view/astrbot_plugin_ctm/login
  // 登录成功后换成 .../status。
  // 插件页运行在 sandbox iframe 里（无 allow-same-origin / 无顶层导航），
  // 无法跳到面板的 status 路由；登录后在当前页通过 bridge 渲染记忆空间摘要。
  async function loadSpace() {
    spaceStats.replaceChildren();
    spaceMemories.replaceChildren();
    setStatus(authedStatus, "正在读取记忆数据…");
    const tiles = [
      ["长期记忆", "–"],
      ["话题", "–"],
      ["决策", "–"],
      ["会话", "–"],
    ];
    try {
      const overview = await api("/overview");
      const memoryData = await api("/memories", { params: { limit: 4 } });
      const diag = overview.diag || {};
      const tables = overview.tables || {};
      const items = memoryData.items || [];
      tiles[0][1] = String((overview.longterm && overview.longterm.items) ?? items.length);
      tiles[1][1] = String(tables.topics ?? "–");
      tiles[2][1] = String(diag.decisions ?? "–");
      tiles[3][1] = String(tables.sessions ?? "–");
      for (const [label, value] of tiles) {
        const tile = document.createElement("div");
        tile.className = "space-tile";
        const key = document.createElement("span");
        key.textContent = label;
        const val = document.createElement("strong");
        val.textContent = value;
        tile.append(key, val);
        spaceStats.appendChild(tile);
      }
      if (!items.length) {
        const empty = document.createElement("li");
        empty.className = "space-empty";
        empty.textContent = "还没有长期记忆，先去聊几句吧。";
        spaceMemories.appendChild(empty);
      }
      for (const row of items) {
        const li = document.createElement("li");
        const tag = document.createElement("span");
        tag.className = "space-kind";
        tag.textContent = row.kind || "记忆";
        const text = document.createElement("span");
        text.textContent = row.slot_key
          ? `${row.slot_key}: ${row.content}`
          : row.content || "";
        li.append(tag, text);
        spaceMemories.appendChild(li);
      }
      setStatus(
        authedStatus,
        `已同步 · ${new Date().toLocaleTimeString("zh-CN", { hour12: false })}`
      );
    } catch (error) {
      setStatus(
        authedStatus,
        `数据读取失败：${error && error.message ? error.message : "未知错误"}`,
        "bad"
      );
    }
  }

  // ------------------------------------------------------------------ 通用 UI
  function setStatus(node, text, kind = "") {
    node.textContent = text || "";
    node.classList.toggle("show", Boolean(text));
    node.classList.remove("ok", "bad");
    if (kind) node.classList.add(kind);
  }

  function setFieldError(field, node, message) {
    const invalid = Boolean(message);
    field.classList.toggle("invalid", invalid);
    node.textContent = message || "";
    const input = field.querySelector("input");
    if (input) input.setAttribute("aria-invalid", invalid ? "true" : "false");
  }

  function shake(node) {
    if (!node) return;
    node.classList.remove("shake");
    void node.offsetWidth;
    node.classList.add("shake");
  }

  function setCreateBusy(value) {
    busy = value;
    createSubmit.disabled = value;
    createSubmit.classList.toggle("loading", value);
    createSpinner.hidden = !value;
    createLabel.textContent = value ? "正在创建…" : "创建账户";
    createForm.setAttribute("aria-busy", value ? "true" : "false");
  }

  const detailModal = $("detail-modal");
  if (detailModal) {
    detailModal.addEventListener("click", (event) => {
      if (event.target === detailModal) closeDetail();
    });
    $("detail-close")?.addEventListener("click", () => closeDetail());
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !detailModal.hidden) closeDetail();
    });
  }

  const bootRetry = $("boot-retry");
  if (bootRetry) {
    bootRetry.addEventListener("click", () => window.location.reload());
  }

  // 个别宿主页面的 CSS 会覆盖 hidden。
  const guard = document.createElement("style");
  guard.textContent = "[hidden]{display:none !important}";
  document.head.appendChild(guard);

  // ------------------------------------------------------------------ 密码显隐
  function bindReveal(button, input) {
    if (!button || !input) return;
    button.addEventListener("click", () => {
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      button.setAttribute("aria-pressed", show ? "true" : "false");
      button.setAttribute("aria-label", show ? "隐藏密码" : "显示密码");
      const open = button.querySelector(".eye.open");
      const closed = button.querySelector(".eye.closed");
      if (open) open.hidden = show;
      if (closed) closed.hidden = !show;
      input.focus();
    });
  }

  bindReveal(reveal, password);
  bindReveal(revealNew, newPassword);

  // ------------------------------------------------------------------ 校验
  function validateLoginIdentity() {
    const value = identity.value.trim();
    if (!value) return "请输入用户名。";
    if (value.length < 2) return "用户名至少 2 个字符。";
    return "";
  }

  function validateLoginPassword() {
    return password.value ? "" : "请输入密码。";
  }

  function validateNewUsername() {
    const value = newUsername.value.trim();
    if (!value) return "请输入用户名。";
    if (value.length < 2) return "至少 2 个字符。";
    if (/\s/.test(value)) return "用户名不能包含空格。";
    if (!/^[\w\u4e00-\u9fa5.-]{2,20}$/.test(value)) {
      return "可用中英文、数字、下划线、点或短横线（2–20 位）。";
    }
    return "";
  }

  function validateNewPassword() {
    const value = newPassword.value;
    if (!value) return "请设置密码。";
    if (value.length < 6) return "密码至少 6 位。";
    if (value.length > 64) return "密码最多 64 位。";
    return "";
  }

  function validateConfirm() {
    if (!confirmPassword.value) return "请再输入一次密码。";
    if (confirmPassword.value !== newPassword.value) return "两次输入的密码不一致。";
    return "";
  }

  function clearOnInput(field, node, validate) {
    const input = field.querySelector("input");
    if (!input) return;
    input.addEventListener("input", () => {
      if (field.classList.contains("invalid")) {
        const message = validate();
        if (!message) setFieldError(field, node, "");
      }
    });
  }

  clearOnInput(identityField, identityError, validateLoginIdentity);
  clearOnInput(passwordField, passwordError, validateLoginPassword);
  clearOnInput(usernameField, usernameError, validateNewUsername);
  clearOnInput(newPasswordField, newPasswordError, validateNewPassword);
  clearOnInput(confirmField, confirmError, validateConfirm);

  // ------------------------------------------------------------------ 登录
  loginForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy) return;
    setStatus(status, "");

    const identityMessage = validateLoginIdentity();
    const passwordMessage = validateLoginPassword();
    setFieldError(identityField, identityError, identityMessage);
    setFieldError(passwordField, passwordError, passwordMessage);
    if (identityMessage) {
      shake(identityField.querySelector(".control"));
      identity.focus();
      return;
    }
    if (passwordMessage) {
      shake(passwordField.querySelector(".control"));
      password.focus();
      return;
    }

    busy = true;
    submit.disabled = true;
    submit.classList.add("loading");
    spinner.hidden = false;
    submitLabel.textContent = "正在验证…";

    try {
      const result = await api("/auth/login", {
        method: "POST",
        body: {
          username: identity.value.trim(),
          password: password.value,
        },
      });
      state.registered = true;
      if (result.session_token) saveToken(result.session_token);
      setStatus(status, `欢迎回来，${result.username}。正在进入记忆空间…`, "ok");
      showAuthed(result.username, { message: "登录成功。" });
      loadSpace();
    } catch (error) {
      setStatus(status, error.message || "登录失败，请稍后再试。", "bad");
      setFieldError(identityField, identityError, error.message || "登录失败。");
      shake(loginCard);
      password.value = "";
      password.focus();
    } finally {
      busy = false;
      submit.disabled = false;
      submit.classList.remove("loading");
      spinner.hidden = true;
      submitLabel.textContent = "进入记忆空间";
    }
  });

  // ------------------------------------------------------------------ 创建账户
  createForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy) return;
    setStatus(createStatus, "");

    const usernameMessage = validateNewUsername();
    const passwordMessage = validateNewPassword();
    const confirmMessage = validateConfirm();
    setFieldError(usernameField, usernameError, usernameMessage);
    setFieldError(newPasswordField, newPasswordError, passwordMessage);
    setFieldError(confirmField, confirmError, confirmMessage);
    if (usernameMessage) {
      shake(usernameField.querySelector(".control"));
      newUsername.focus();
      return;
    }
    if (passwordMessage) {
      shake(newPasswordField.querySelector(".control"));
      newPassword.focus();
      return;
    }
    if (confirmMessage) {
      shake(confirmField.querySelector(".control"));
      confirmPassword.focus();
      return;
    }

    setCreateBusy(true);
    try {
      const result = await api("/auth/register", {
        method: "POST",
        body: {
          username: newUsername.value.trim(),
          password: newPassword.value,
        },
      });
      state.registered = true;
      state.authenticated = true;
      state.username = result.username;
      if (result.session_token) saveToken(result.session_token);
      createForm.reset();
      goStep(3);
    } catch (error) {
      if (
        error.code === "already_registered" ||
        String(error.message || "").includes("已经创建")
      ) {
        state.registered = true;
        state.username = newUsername.value.trim() || state.username;
        setStatus(createStatus, error.message, "bad");
        onOnboardLogin();
        return;
      }
      setStatus(createStatus, error.message || "创建失败，请稍后再试。", "bad");
      if (error.code === "invalid_username") {
        setFieldError(usernameField, usernameError, error.message);
        shake(usernameField.querySelector(".control"));
      } else if (error.code === "invalid_password") {
        setFieldError(newPasswordField, newPasswordError, error.message);
        shake(newPasswordField.querySelector(".control"));
      }
    } finally {
      setCreateBusy(false);
    }
  });

  // ------------------------------------------------------------------ 教程导航
  function onOnboardLogin() {
    if (state.authenticated) {
      showAuthed(state.username, { message: "账户已创建。" });
      loadSpace();
      return;
    }
    showLogin({
      prefill: state.username,
      message: state.username ? "请输入密码登录。" : "",
    });
  }

  onboardNext.addEventListener("click", () => goStep(2));
  onboardBack.addEventListener("click", () => goStep(1));
  onboardSkip.addEventListener("click", () => showLogin());
  onboardLogin.addEventListener("click", onOnboardLogin);

  startWrap.addEventListener("click", (event) => {
    if (event.target && event.target.id === "start-onboarding") {
      event.preventDefault();
      if (state.registered) {
        setStatus(status, "这台设备已有账户，请直接登录。");
        return;
      }
      showOnboarding(1);
    }
  });



  // ------------------------------------------------------------------ 纯 SVG 图表（零依赖）
  const SVG_NS = "http://www.w3.org/2000/svg";

  function svgNode(tag, attrs = {}) {
    const element = document.createElementNS(SVG_NS, tag);
    for (const [key, value] of Object.entries(attrs)) {
      element.setAttribute(key, String(value));
    }
    return element;
  }

  function chartLegend(series) {
    const legend = node("div", "chart-legend");
    for (const item of series) {
      const entry = node("span");
      const dot = node("i");
      dot.style.background = item.color;
      entry.append(dot, node("span", null, item.name));
      legend.appendChild(entry);
    }
    return legend;
  }

  function lineChart(series, { width = 760, height = 190 } = {}) {
    const points = series.flatMap((item) => item.data || []);
    if (points.length < 2) {
      return emptyNote("历史点还不多（每分钟采样一次），聊几句后再来看。");
    }
    const pad = { left: 34, right: 12, top: 12, bottom: 24 };
    let minAt = Math.min(...points.map((item) => item.at));
    let maxAt = Math.max(...points.map((item) => item.at));
    if (maxAt - minAt < 60000) {
      minAt -= 1800000;
      maxAt += 1800000;
    }
    const x = (at) =>
      pad.left + ((at - minAt) / (maxAt - minAt)) * (width - pad.left - pad.right);
    const y = (value) =>
      pad.top + (1 - value) * (height - pad.top - pad.bottom);

    const chart = svgNode("svg", {
      viewBox: `0 0 ${width} ${height}`,
      class: "chart",
      role: "img",
      "aria-label": "状态曲线",
    });
    for (let step = 0; step <= 4; step += 1) {
      const value = step / 4;
      const lineY = y(value);
      chart.appendChild(
        svgNode("line", {
          x1: pad.left,
          x2: width - pad.right,
          y1: lineY,
          y2: lineY,
          class: "chart-grid",
        })
      );
      const label = svgNode("text", {
        x: pad.left - 6,
        y: lineY + 3,
        class: "chart-label",
        "text-anchor": "end",
      });
      label.textContent = value.toFixed(2);
      chart.appendChild(label);
    }
    const timeLabel = (at, anchor) => {
      const text = svgNode("text", {
        x: x(at),
        y: height - 6,
        class: "chart-label",
        "text-anchor": anchor,
      });
      const date = new Date(at * 1000);
      text.textContent = `${String(date.getHours()).padStart(2, "0")}:${String(
        date.getMinutes()
      ).padStart(2, "0")}`;
      return text;
    };
    chart.append(
      timeLabel(minAt, "start"),
      timeLabel((minAt + maxAt) / 2, "middle"),
      timeLabel(maxAt, "end")
    );

    for (const item of series) {
      const data = (item.data || []).filter((point) => Number.isFinite(point.at));
      if (!data.length) continue;
      if (data.length >= 2) {
        const polyline = svgNode("polyline", {
          points: data.map((point) => `${x(point.at)},${y(point.value)}`).join(" "),
          class: "chart-line",
          stroke: item.color,
        });
        chart.appendChild(polyline);
        const area = svgNode("polygon", {
          points: `${x(data[0].at)},${y(0)} ${data
            .map((point) => `${x(point.at)},${y(point.value)}`)
            .join(" ")} ${x(data[data.length - 1].at)},${y(0)}`,
          fill: item.color,
          opacity: "0.08",
        });
        chart.insertBefore(area, chart.firstChild.nextSibling);
      }
      const last = data[data.length - 1];
      chart.appendChild(
        svgNode("circle", {
          cx: x(last.at),
          cy: y(last.value),
          r: 3,
          fill: item.color,
        })
      );
    }
    return chart;
  }

  function radarChart(items, { size = 230 } = {}) {
    if (items.length < 3) return emptyNote("数据不足，暂不绘制雷达图。");
    const cx = size / 2;
    const cy = size / 2 + 4;
    const radius = size * 0.31;
    const angle = (index) => -Math.PI / 2 + (index * Math.PI * 2) / items.length;
    const point = (index, ratio) => [
      cx + Math.cos(angle(index)) * radius * ratio,
      cy + Math.sin(angle(index)) * radius * ratio,
    ];
    const chart = svgNode("svg", {
      viewBox: `0 0 ${size} ${size}`,
      class: "chart chart-radar",
      role: "img",
      "aria-label": "状态雷达",
    });
    for (const ratio of [0.25, 0.5, 0.75, 1]) {
      const ring = svgNode("polygon", {
        points: items
          .map((_, index) => point(index, ratio).join(","))
          .join(" "),
        class: "chart-grid-ring",
      });
      chart.appendChild(ring);
    }
    items.forEach((item, index) => {
      const [ax, ay] = point(index, 1);
      chart.appendChild(
        svgNode("line", {
          x1: cx,
          y1: cy,
          x2: ax,
          y2: ay,
          class: "chart-grid",
        })
      );
      const [lx, ly] = point(index, 1.2);
      const label = svgNode("text", {
        x: lx,
        y: ly,
        class: "chart-label",
        "text-anchor": lx > cx + 2 ? "start" : lx < cx - 2 ? "end" : "middle",
        "dominant-baseline": "middle",
      });
      label.textContent = item.label;
      chart.appendChild(label);
    });
    const polygon = svgNode("polygon", {
      points: items
        .map((item, index) =>
          point(index, Math.max(0.04, Math.min(1, Number(item.value) || 0))).join(",")
        )
        .join(" "),
      class: "chart-radar-data",
    });
    chart.appendChild(polygon);
    return chart;
  }

  function barChart(items) {
    const box = node("div", "bar-chart");
    const max = Math.max(1, ...items.map((item) => Number(item.value) || 0));
    for (const item of items) {
      const row = node("div", "bar-row");
      row.append(node("span", "bar-label", item.label));
      const track = node("div", "bar-track");
      const fill = node("i");
      fill.style.width = `${Math.round(((Number(item.value) || 0) / max) * 100)}%`;
      if (item.color) fill.style.background = item.color;
      track.appendChild(fill);
      row.append(track, node("span", "bar-value", String(item.value ?? 0)));
      box.appendChild(row);
    }
    return box;
  }

  // ------------------------------------------------------------------ 同行小屋后台
  const TAB_TITLES = {
    overview: "概览",
    memories: "长期记忆",
    topics: "话题",
    turns: "决策",
    character: "角色状态",
    care: "主动关怀",
    strategies: "策略",
    health: "健康",
  };

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined && text !== null) element.textContent = String(text);
    return element;
  }

  function panel(title, child) {
    const box = node("div", "panel-block");
    if (title) box.appendChild(node("h3", null, title));
    box.appendChild(child);
    return box;
  }

  function emptyNote(text) {
    return node("p", "console-empty", text);
  }

  function foldPanel(title, content, { copyText = "" } = {}) {
    const box = node("div", "panel-block");
    const head = node("div", "panel-head");
    const heading = node("h3", null, title);
    heading.style.margin = "0";
    const tools = node("div", "fold-tools");
    const toggle = node("button", null, "收起");
    const copy = node("button", null, "复制");
    toggle.type = "button";
    copy.type = "button";
    const body = node("div", "fold-body");
    body.appendChild(content);
    toggle.addEventListener("click", () => {
      body.hidden = !body.hidden;
      toggle.textContent = body.hidden ? "展开" : "收起";
    });
    copy.addEventListener("click", async () => {
      const text = copyText || body.textContent || "";
      try {
        await navigator.clipboard.writeText(text);
        copy.textContent = "已复制";
      } catch (error) {
        copy.textContent = "复制失败";
      }
      window.setTimeout(() => {
        copy.textContent = "复制";
      }, 1400);
    });
    tools.append(toggle, copy);
    head.append(heading, tools);
    box.append(head, body);
    return box;
  }

  const PLATFORM_LABELS = {
    webchat: "网页聊天",
    default: "QQ",
    aiocqhttp: "QQ",
    qq_official: "QQ 官方",
    telegram: "Telegram",
    lark: "飞书",
    dingtalk: "钉钉",
    wecom: "企业微信",
    weixin_personal_pxjc: "微信",
  };

  function sessionLabel(value) {
    const text = String(value || "");
    const parts = text.split(":");
    if (parts.length < 2) return text || "–";
    const isScope = parts[0] === "user" || parts[0] === "group";
    const platform = isScope && parts[1] ? parts[1] : parts[0];
    let label = PLATFORM_LABELS[platform];
    if (!label && platform.startsWith("weixin")) label = "微信";
    if (!label) label = platform;
    const tail = isScope ? parts.slice(2).join(":") : parts[parts.length - 1];
    if (tail.toLowerCase().includes("astrbot")) return `${label} · 测试`;
    const match = tail.match(/[A-Za-z0-9]{3,}/g);
    const token = match && match.length ? match[0] : "";
    const suffix = token.slice(0, 4).toUpperCase();
    return suffix ? `${label} · ${suffix}` : label;
  }

  function fmtShort(value) {
    const seconds = Number(value);
    if (!Number.isFinite(seconds) || seconds <= 0) return "–";
    const date = new Date(seconds * 1000);
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    const clock = `${pad(date.getHours())}:${pad(date.getMinutes())}`;
    const sameYear = date.getFullYear() === now.getFullYear();
    const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const startOfDate = new Date(date.getFullYear(), date.getMonth(), date.getDate());
    const dayDiff = Math.round((startOfToday - startOfDate) / 86400000);
    if (dayDiff === 0) return `今天 ${clock}`;
    if (dayDiff === 1) return `昨天 ${clock}`;
    if (sameYear) return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${clock}`;
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
  }

  function levelFor(value) {
    const text = String(value || "").toLowerCase();
    if (["ok", "active", "continue", "sent", "acked", "delivered"].includes(text)) {
      return "ok";
    }
    if (["pending", "soft_boundary", "candidate", "new_topic"].includes(text)) {
      return "warn";
    }
    if (["error", "hard_switch", "expired", "skipped", "stale"].includes(text)) {
      return "error";
    }
    if (["archived", "popped", "info", "none"].includes(text)) return "info";
    return "info";
  }

  function badgeCell(value) {
    const text = String(value || "–");
    return node("span", `badge ${levelFor(text)}`, text);
  }

  function openDetail(title, text) {
    const modal = $("detail-modal");
    const titleNode = $("detail-title");
    const bodyNode = $("detail-body");
    if (!modal || !titleNode || !bodyNode) return;
    titleNode.textContent = title || "详情";
    bodyNode.textContent = String(text || "");
    modal.hidden = false;
    document.body.classList.add("modal-open");
    $("detail-close")?.focus();
  }

  function closeDetail() {
    const modal = $("detail-modal");
    if (!modal) return;
    modal.hidden = true;
    document.body.classList.remove("modal-open");
  }

  function appendCell(tr, cell) {
    let td;
    if (cell instanceof window.Node) {
      td = node("td");
      td.appendChild(cell);
    } else if (cell && typeof cell === "object") {
      td = node("td", cell.wrap ? "wrap" : null);
      if (cell.wrap) {
        const inner = node("div", "clamp", cell.text ?? "–");
        if (cell.title) inner.title = String(cell.title);
        inner.addEventListener("click", () =>
          openDetail(cell.detailTitle || "详情", cell.text ?? "")
        );
        td.appendChild(inner);
      } else {
        td.textContent = String(cell.text ?? "–");
        if (cell.title) td.title = String(cell.title);
      }
    } else {
      td = node("td", null, cell ?? "–");
    }
    tr.appendChild(td);
  }

  function cellText(cell) {
    if (cell instanceof window.Node) return cell.textContent || "";
    if (cell && typeof cell === "object") return String(cell.text ?? "");
    return String(cell ?? "");
  }

  function table(headers, rows, options = {}) {
    const pageSize = options.pageSize || 10;
    const statusColumn = options.statusColumn ?? -1;
    const tableId = options.tableId || "";
    const storageKey = tableId ? `ctm.cols.${tableId}` : "";
    const wrap = node("div", "table-wrap");
    if (!rows.length) {
      wrap.appendChild(emptyNote("暂无记录。"));
      return wrap;
    }

    // 自动隐藏整列为 0 的列；用户手动选择过的列设置优先并持久化。
    const hidden = new Set();
    for (let index = 0; index < headers.length; index += 1) {
      if (rows.every((row) => cellText(row[index]) === "0")) hidden.add(index);
    }
    if (storageKey) {
      try {
        const stored = JSON.parse(localStorage.getItem(storageKey) || "null");
        if (Array.isArray(stored)) {
          hidden.clear();
          stored
            .map((value) => Number(value))
            .filter((value) => Number.isInteger(value) && value >= 0 && value < headers.length)
            .forEach((value) => hidden.add(value));
        }
      } catch (error) {
        // 忽略损坏的本地设置
      }
    }
    function persist() {
      if (!storageKey) return;
      try {
        localStorage.setItem(storageKey, JSON.stringify([...hidden]));
      } catch (error) {
        // 忽略隐私模式限制
      }
    }

    const toolbar = node("div", "table-toolbar");
    const search = document.createElement("input");
    search.type = "search";
    search.className = "table-search";
    search.placeholder = options.searchPlaceholder || "搜索…";
    const filter = document.createElement("select");
    filter.className = "table-filter";
    const statuses =
      statusColumn >= 0
        ? [...new Set(rows.map((row) => cellText(row[statusColumn])).filter(Boolean))]
        : [];
    filter.appendChild(new Option("全部状态", ""));
    for (const status of statuses) filter.appendChild(new Option(status, status));
    if (!statuses.length) filter.hidden = true;
    const columnMenu = document.createElement("details");
    columnMenu.className = "column-menu";
    const columnSummary = document.createElement("summary");
    columnSummary.textContent = "列";
    const columnPop = node("div", "column-pop");
    headers.forEach((header, index) => {
      const label = document.createElement("label");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = !hidden.has(index);
      checkbox.addEventListener("change", () => {
        if (!checkbox.checked) {
          const visibleCount = headers.length - hidden.size;
          if (visibleCount <= 1) {
            checkbox.checked = true;
            return;
          }
          hidden.add(index);
        } else {
          hidden.delete(index);
        }
        persist();
        render();
      });
      label.append(checkbox, node("span", null, header));
      columnPop.appendChild(label);
    });
    columnMenu.append(columnSummary, columnPop);
    toolbar.append(search, filter, columnMenu);

    const tableEl = node("table");
    const thead = document.createElement("thead");
    const headRow = document.createElement("tr");
    thead.appendChild(headRow);
    const tbody = document.createElement("tbody");

    const footer = node("div", "table-footer");
    const info = node("span", "table-info", "");
    const pager = node("div", "table-pager");
    const prev = node("button", "ghost", "上一页");
    const pageLabel = node("span", "page-label", "");
    const next = node("button", "ghost", "下一页");
    for (const button of [prev, next]) button.type = "button";
    pager.append(prev, pageLabel, next);
    footer.append(info, pager);

    let query = "";
    let statusFilter = "";
    let page = 0;

    function filtered() {
      const needle = query.trim().toLowerCase();
      return rows.filter((row) => {
        if (statusFilter && statusColumn >= 0) {
          if (cellText(row[statusColumn]) !== statusFilter) return false;
        }
        if (!needle) return true;
        const haystack = headers
          .map((header, index) => (hidden.has(index) ? "" : `${header} ${cellText(row[index])}`))
          .join(" ")
          .toLowerCase();
        return haystack.includes(needle);
      });
    }

    function render() {
      const data = filtered();
      const pages = Math.max(1, Math.ceil(data.length / pageSize));
      page = Math.max(0, Math.min(page, pages - 1));
      headRow.replaceChildren();
      headers.forEach((header, index) => {
        if (!hidden.has(index)) headRow.appendChild(node("th", null, header));
      });
      tbody.replaceChildren();
      for (const row of data.slice(page * pageSize, (page + 1) * pageSize)) {
        const tr = document.createElement("tr");
        row.forEach((cell, index) => {
          if (!hidden.has(index)) appendCell(tr, cell);
        });
        tbody.appendChild(tr);
      }
      if (!data.length) {
        const tr = document.createElement("tr");
        const td = node("td", null, "没有匹配的记录。");
        td.colSpan = headers.length - hidden.size;
        tr.appendChild(td);
        tbody.appendChild(tr);
      }
      info.textContent = `共 ${data.length} 条${data.length !== rows.length ? `（全部 ${rows.length}）` : ""}`;
      pageLabel.textContent = `第 ${page + 1} / ${pages} 页`;
      prev.disabled = page <= 0;
      next.disabled = page >= pages - 1;
    }

    search.addEventListener("input", () => {
      query = search.value;
      page = 0;
      render();
    });
    filter.addEventListener("change", () => {
      statusFilter = filter.value;
      page = 0;
      render();
    });
    prev.addEventListener("click", () => {
      page -= 1;
      render();
    });
    next.addEventListener("click", () => {
      page += 1;
      render();
    });

    tableEl.append(thead, tbody);
    wrap.append(toolbar, tableEl, footer);
    render();
    return wrap;
  }

  function fmtTime(value) {
    const seconds = Number(value);
    if (!Number.isFinite(seconds) || seconds <= 0) return "–";
    return new Date(seconds * 1000).toLocaleString("zh-CN", { hour12: false });
  }

  function shortSession(value) {
    const text = String(value || "");
    const parts = text.split(":");
    return parts.length >= 3 ? `${parts[0]}:${parts.slice(2).join(":")}` : text || "–";
  }

  function statTiles(items) {
    const grid = node("div", "console-stats");
    for (const [label, value] of items) {
      const tile = node("div", "console-tile");
      tile.append(node("span", null, label), node("strong", null, value));
      grid.appendChild(tile);
    }
    return grid;
  }

  function showConsole() {
    showView("console");
    consoleUser.textContent = state.username || "–";
    switchTab(activeTab);
  }

  function switchTab(tab) {
    activeTab = TAB_TITLES[tab] ? tab : "overview";
    for (const button of consoleNav.querySelectorAll("button")) {
      button.classList.toggle("is-active", button.dataset.tab === activeTab);
    }
    consoleTitle.textContent = TAB_TITLES[activeTab];
    loadTab(activeTab);
  }

  async function loadTab(tab) {
    consoleBody.replaceChildren();
    const pending = emptyNote("正在读取…");
    consoleBody.appendChild(pending);
    setStatus(consoleStatus, "");
    try {
      if (tab === "overview") await renderOverviewTab();
      else if (tab === "memories") await renderMemoriesTab();
      else if (tab === "topics") await renderTopicsTab();
      else if (tab === "turns") await renderTurnsTab();
      else if (tab === "character") await renderCharacterTab();
      else if (tab === "care") await renderCareTab();
      else if (tab === "strategies") await renderStrategiesTab();
      else await renderHealthTab();
      pending.remove();
      setStatus(consoleStatus, "");
    } catch (error) {
      consoleBody.replaceChildren();
      const failed = emptyNote(
        `读取失败：${error && error.message ? error.message : "未知错误"}`
      );
      failed.classList.add("bad");
      consoleBody.appendChild(failed);
      setStatus(consoleStatus, "请稍后点「刷新」重试。", "bad");
    }
  }

  function greeting() {
    const hour = new Date().getHours();
    if (hour < 5) return "夜深了";
    if (hour < 9) return "早上好";
    if (hour < 12) return "上午好";
    if (hour < 14) return "中午好";
    if (hour < 18) return "下午好";
    if (hour < 23) return "晚上好";
    return "夜深了";
  }

  function levelText(value, low, high, lowText, midText, highText) {
    if (value < low) return lowText;
    if (value < high) return midText;
    return highText;
  }

  async function renderOverviewTab() {
    const overview = await api("/overview");
    const diag = overview.diag || {};
    const tables = overview.tables || {};
    const longterm = overview.longterm || {};
    let character = null;
    try {
      const data = await api("/character");
      if (data.enabled && (data.items || []).length) character = data.items[0];
    } catch (error) {
      character = null;
    }
    let pendingCare = 0;
    try {
      const intents = await api("/intents", { params: { limit: 50 } });
      pendingCare = (intents.items || []).filter((row) => row.status === "pending").length;
    } catch (error) {
      pendingCare = 0;
    }

    const hero = node("div", "warm-hero");
    hero.appendChild(node("h3", null, `${greeting()}，${state.username || "朋友"}`));
    if (character) {
      hero.appendChild(
        node(
          "p",
          null,
          `小屋现在：精力${levelText(character.energy, 0.4, 0.7, "偏低", "正常", "充足")}（${Number(character.energy).toFixed(2)}）· 心情${levelText(character.mood, 0.4, 0.65, "有点低", "平稳", "不错")}（${Number(character.mood).toFixed(2)}）；${character.time_context || "刚聊过"}。` +
            (pendingCare ? ` 有 ${pendingCare} 条主动关怀在等你。` : " 今天也在这里陪你。")
        )
      );
    } else {
      hero.appendChild(
        node("p", null, "今天也在这里陪你。每轮只注入一次记忆，安静但不缺席。")
      );
    }
    consoleBody.appendChild(hero);

    consoleBody.appendChild(
      statTiles([
        ["长期记忆", String(longterm.items ?? "–")],
        ["话题", String(tables.topics ?? "–")],
        ["决策", String(diag.decisions ?? "–")],
        ["会话", String(tables.sessions ?? "–")],
      ])
    );

    const selfcheck = overview.selfcheck || {};
    const list = node("div");
    for (const item of selfcheck.items || []) {
      const row = node("div", "selfcheck-row");
      const level = String(item.level || "info");
      row.append(
        node("span", `badge ${level}`, level),
        node("strong", null, item.title || ""),
        node("span", null, item.detail || "")
      );
      list.appendChild(row);
    }
    const selfcheckText = (selfcheck.items || [])
      .map((item) => `[${item.level}] ${item.title}: ${item.detail}`)
      .join("\n");
    consoleBody.appendChild(
      foldPanel(
        `自检 · ${selfcheck.ok ? "通过" : "有阻断项"}`,
        list.childElementCount ? list : emptyNote("暂无自检数据"),
        { copyText: selfcheckText }
      )
    );

    const info = node("div");
    const entries = [
      ["运行模式", overview.topic?.mode],
      ["聚合窗口", `${overview.aggregation?.debounce_seconds ?? "–"}s`],
      ["注入预算", `${overview.budget?.injection_tokens ?? "–"} tokens`],
      ["长期记忆开关", overview.longterm?.enabled ? "开" : "关"],
      ["数据库", overview.db?.ok ? `${(overview.db.size_bytes / 1024).toFixed(0)} KB / ${overview.db.tables} 表` : "异常"],
    ];
    for (const [key, value] of entries) {
      const line = node("div", "relation-line");
      line.append(node("span", null, key), node("strong", null, value ?? "–"));
      info.appendChild(line);
    }
    consoleBody.appendChild(panel("运行信息", info));
  }

  async function renderMemoriesTab() {
    const data = await api("/memories", { params: { limit: 50 } });
    const items = data.items || [];
    if (!items.length) {
      consoleBody.appendChild(panel("长期记忆", emptyNote("还没有长期记忆。")));
      return;
    }
    consoleBody.appendChild(
      panel(
        `长期记忆 · ${items.length} 条`,
        table(
          ["时间", "作用域", "类型", "状态", "内容"],
          items.map((row) => [
            fmtShort(row.at),
            { text: sessionLabel(row.scope), title: row.scope },
            row.kind || "–",
            badgeCell(row.status || "–"),
            {
              text: row.slot_key ? `${row.slot_key}: ${row.content}` : row.content || "",
              wrap: true,
              title: row.content || "",
              detailTitle: "长期记忆",
            },
          ]),
          { statusColumn: 3, tableId: "memories", searchPlaceholder: "搜索内容 / 类型 / 作用域…" }
        )
      )
    );
  }

  async function renderTopicsTab() {
    const data = await api("/topics", { params: { limit: 50 } });
    const items = data.items || [];
    consoleBody.appendChild(
      panel(
        `最近话题 · ${items.length} 条`,
        items.length
          ? table(
              ["时间", "会话", "标题", "摘要", "状态"],
              items.map((row) => [
                fmtShort(row.at),
                { text: sessionLabel(row.session), title: row.session },
                {
                  text: row.title || "–",
                  wrap: true,
                  title: row.title || "",
                  detailTitle: "话题标题",
                },
                row.summary
                  ? {
                      text: row.summary,
                      wrap: true,
                      title: row.summary,
                      detailTitle: "话题摘要",
                    }
                  : "（轻话题·无摘要）",
                badgeCell(row.status || "–"),
              ]),
              { statusColumn: 4, tableId: "topics", searchPlaceholder: "搜索标题 / 摘要 / 会话…" }
            )
          : emptyNote("暂无话题。")
      )
    );
  }

  async function renderTurnsTab() {
    const data = await api("/turns", { params: { limit: 50 } });
    const items = data.items || [];
    consoleBody.appendChild(
      panel(
        `最近决策 · ${items.length} 条`,
        items.length
          ? table(
              ["时间", "会话", "动作", "人格", "Tokens", "丢弃"],
              items.map((row) => [
                fmtShort(row.at),
                { text: sessionLabel(row.session), title: row.session },
                badgeCell(row.action || "–"),
                row.persona || "–",
                String(row.tokens ?? "–"),
                String(row.dropped ?? "–"),
              ]),
              { statusColumn: 2, tableId: "turns", searchPlaceholder: "搜索会话 / 动作 / 人格…" }
            )
          : emptyNote("暂无决策记录。")
      )
    );
  }

  async function renderStrategiesTab() {
    const data = await api("/strategies");
    const relation = await api("/relation", { params: { limit: 60 } });
    const sourceText = Object.entries(data.sources || {})
      .map(([key, value]) => `${key}:${value}`)
      .join(" / ") || "无";
    const bucketText = (data.similarity_buckets || [])
      .map((bucket) => `${bucket.label} ${bucket.count}`)
      .join(" / ") || "无";
    consoleBody.appendChild(
      statTiles([
        ["决策样本", String(data.total ?? "–")],
        ["判定来源", sourceText],
        ["相似度分桶", bucketText],
        ["覆盖审计", String((data.override_audit || []).length)],
      ])
    );

    consoleBody.appendChild(
      panel(
        "判定来源分布",
        barChart(
          Object.entries(data.sources || {}).map(([label, value]) => ({
            label,
            value,
            color: label === "llm" ? "#b7a5ff" : "#7de8d6",
          }))
        )
      )
    );
    consoleBody.appendChild(
      panel(
        "相似度分桶",
        barChart(
          (data.similarity_buckets || []).map((bucket) => ({
            label: bucket.label,
            value: bucket.count,
            color: "#ffb48a",
          }))
        )
      )
    );

    const series = relation.items || [];
    const relationBox = node("div");
    const latest = series.slice(-5).reverse();
    if (!latest.length) {
      relationBox.appendChild(emptyNote("暂无关系快照（新决策开始记录）。"));
    }
    for (const point of latest) {
      const line = node("div", "relation-line");
      line.appendChild(node("span", null, fmtShort(point.at)));
      line.appendChild(node("span", null, `张力 ${Number(point.tension).toFixed(2)}`));
      const bar = node("div", "relation-bar");
      const fill = node("i");
      fill.style.width = `${Math.round(Number(point.tension) * 100)}%`;
      bar.appendChild(fill);
      line.appendChild(bar);
      relationBox.appendChild(line);
    }
    consoleBody.appendChild(panel("关系张力（最近 5 条）", relationBox));

    const form = document.createElement("form");
    form.className = "override-form";
    const sessionInput = document.createElement("input");
    sessionInput.placeholder = "会话 unified_msg_origin";
    sessionInput.required = true;
    const actionSelect = document.createElement("select");
    for (const [value, label] of [
      ["continue", "continue · 继续"],
      ["soft_boundary", "soft_boundary · 软切"],
      ["hard_switch", "hard_switch · 硬切"],
    ]) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      actionSelect.appendChild(option);
    }
    const submitOverride = node("button", "ghost", "覆盖下一轮");
    submitOverride.type = "submit";
    form.append(sessionInput, actionSelect, submitOverride);
    let overrideArmed = false;
    let overrideTimer = null;
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const sessionId = sessionInput.value.trim();
      if (!sessionId) {
        setStatus(consoleStatus, "请填写会话 ID。", "bad");
        return;
      }
      // 二次确认：避免误触改动下一轮判定。
      if (!overrideArmed) {
        overrideArmed = true;
        submitOverride.textContent = "再点一次确认覆盖";
        window.clearTimeout(overrideTimer);
        overrideTimer = window.setTimeout(() => {
          overrideArmed = false;
          submitOverride.textContent = "覆盖下一轮";
        }, 5000);
        return;
      }
      overrideArmed = false;
      window.clearTimeout(overrideTimer);
      submitOverride.textContent = "覆盖下一轮";
      try {
        await api("/judge/override", {
          method: "POST",
          body: { session_id: sessionId, action: actionSelect.value },
        });
        setStatus(consoleStatus, "已登记一次性覆盖：下一轮生效，10 分钟内有效。", "ok");
        sessionInput.value = "";
      } catch (error) {
        setStatus(consoleStatus, `覆盖失败：${error.message || error}`, "bad");
      }
    });
    const overrideBox = node("div");
    overrideBox.appendChild(
      emptyNote("一次性纠正：只影响下一轮判定，10 分钟 TTL，用掉即删。")
    );
    overrideBox.appendChild(form);
    consoleBody.appendChild(panel("一次性判定纠正", overrideBox));

    const recent = data.recent || [];
    consoleBody.appendChild(
      panel(
        `最近原因链 · ${recent.length} 条`,
        recent.length
          ? table(
              ["时间", "会话", "动作", "判定", "来源", "相似度"],
              recent.map((row) => [
                fmtShort(row.at),
                { text: sessionLabel(row.session), title: row.session },
                badgeCell(row.action || "–"),
                badgeCell(row.verdict || "–"),
                row.source || "–",
                String(row.similarity ?? "–"),
              ]),
              { statusColumn: 3, tableId: "strategies", searchPlaceholder: "搜索会话 / 判定 / 来源…" }
            )
          : emptyNote("暂无判定记录。")
      )
    );
  }

  async function renderCharacterTab() {
    const data = await api("/character");
    if (!data.enabled) {
      consoleBody.appendChild(
        panel("角色状态", emptyNote("角色状态层未启用（character.enabled=false）。"))
      );
      return;
    }
    const items = data.items || [];
    if (!items.length) {
      consoleBody.appendChild(
        panel("角色状态", emptyNote("还没有角色状态，聊几句后就会开始生长。"))
      );
    }
    for (const item of items) {
      const card = node("div", "character-card");
      const head = node("div", "character-head");
      head.append(
        node("span", "character-name", `persona · ${item.persona_key}`),
        node("span", "character-time", item.time_context || "")
      );
      card.appendChild(head);

      for (const [label, value, className] of [
        ["精力", Number(item.energy), "energy"],
        ["心情", Number(item.mood), "mood"],
      ]) {
        const meter = node("div", `meter ${className}`);
        const row = node("div", "meter-row");
        row.append(node("span", null, label), node("strong", null, value.toFixed(2)));
        const bar = node("div", "meter-bar");
        const fill = node("i");
        fill.style.width = `${Math.round(value * 100)}%`;
        bar.appendChild(fill);
        meter.append(row, bar);
        card.appendChild(meter);
      }

      if ((item.reasons || []).length) {
        const reasons = node("div", "character-reasons");
        for (const reason of item.reasons) {
          reasons.appendChild(node("span", "reason-chip", reason));
        }
        card.appendChild(reasons);
      }
      consoleBody.appendChild(
        panel(`角色状态 · ${items.length} 个 persona`, card)
      );
    }

    let latestRelation = null;
    try {
      const relation = await api("/relation", { params: { limit: 5 } });
      latestRelation = (relation.items || []).slice(-1)[0] || null;
    } catch (error) {
      latestRelation = null;
    }

    const personaKey = (items[0] && items[0].persona_key) || "default";
    let history = [];
    try {
      const data = await api("/character/history", {
        params: { hours: 24, persona_key: personaKey },
      });
      history = data.items || [];
    } catch (error) {
      history = [];
    }
    const energySeries = history.map((row) => ({ at: Number(row.at), value: Number(row.energy) }));
    const moodSeries = history.map((row) => ({ at: Number(row.at), value: Number(row.mood) }));
    const chartSeries = [
      { name: "精力", color: "#ffb48a", data: energySeries },
      { name: "心情", color: "#7de8d6", data: moodSeries },
    ];
    const chartBox = node("div", "chart-box");
    if (history.length >= 2) {
      chartBox.appendChild(chartLegend(chartSeries));
      chartBox.appendChild(lineChart(chartSeries));
    } else {
      const current = items[0] || {};
      chartBox.appendChild(
        emptyNote(
          `曲线从本版本开始记录（每分钟采样一次）。当前：精力 ${Number(current.energy ?? 0).toFixed(2)} · 心情 ${Number(current.mood ?? 0).toFixed(2)}；聊几句后再来看趋势。`
        )
      );
    }
    consoleBody.appendChild(panel("24 小时状态曲线", chartBox));

    if (latestRelation) {
      const radarBox = node("div", "chart-box");
      radarBox.appendChild(
        radarChart(
          [
            { label: "精力", value: Number(items[0]?.energy ?? 0) },
            { label: "心情", value: Number(items[0]?.mood ?? 0) },
            { label: "亲密度", value: Number(latestRelation.intimacy ?? 0) },
            { label: "张力", value: Number(latestRelation.tension ?? 0) },
          ],
          { size: 260 }
        )
      );
      consoleBody.appendChild(panel("当前状态雷达", radarBox));
    }

    const explain = node("div");
    for (const line of [
      "精力：清醒时缓慢下降，睡眠时段恢复，深夜聊天会额外消耗；空闲默认约 2%/小时。",
      "作息：默认按大致 23:30–07:00，前后各 60 分钟作为缓冲（sleep_fuzz_minutes），不要求精确入睡/起床。",
      "心情：向基线缓慢回归，负情绪会下压、正向反馈会回暖，不会被单轮情绪永久带偏。",
      "时段：深夜/清晨/午休由当前时间与上次交互实时派生，不落库。",
      "作用域：按 persona 分开保存，换会话语气一致。",
    ]) {
      explain.appendChild(emptyNote(line));
    }
    consoleBody.appendChild(panel("小屋状态怎么变", explain));

  }

  async function renderCareTab() {
    const data = await api("/intents", { params: { limit: 30 } });
    if (!data.enabled) {
      consoleBody.appendChild(
        panel("主动关怀", emptyNote("主动行为未启用（proactive.enabled=false）。"))
      );
      return;
    }
    const items = data.items || [];
    const counts = { all: items.length };
    for (const row of items) {
      const key = String(row.status || "unknown");
      counts[key] = (counts[key] || 0) + 1;
    }
    const statTilesData = [
      ["待处理", String(counts.pending || 0)],
      ["已投递", String(counts.sent || 0)],
      ["已接管", String(counts.acked || 0)],
      ["跳过/过期", String((counts.skipped || 0) + (counts.expired || 0))],
    ];
    consoleBody.appendChild(statTiles(statTilesData));

    const tabs = node("div", "care-tabs");
    let filter = "all";
    const tabDefs = [
      ["all", `全部 ${counts.all || 0}`],
      ["pending", `待处理 ${counts.pending || 0}`],
      ["sent", `已投递 ${counts.sent || 0}`],
      ["acked", `已接管 ${counts.acked || 0}`],
    ];
    const list = node("div");
    const panelBox = node("div");

    function paint() {
      tabs.replaceChildren();
      for (const [key, label] of tabDefs) {
        const button = node("button", key === filter ? "is-active" : null, label);
        button.type = "button";
        button.addEventListener("click", () => {
          filter = key;
          paint();
        });
        tabs.appendChild(button);
      }
      list.replaceChildren();
      const visible = items.filter(
        (row) => filter === "all" || String(row.status || "") === filter
      );
      for (const row of visible) {
        const item = node("div", "care-item");
        const main = node("div", "care-main");
        main.append(
          node("span", "care-kind", `${row.kind || "care"} · ${row.status || ""}`),
          node("span", null, row.content_hint || "（无内容提示）"),
          node(
            "span",
            "care-meta",
            `${fmtShort(row.created_at)} · 置信度 ${Number(row.confidence ?? 0).toFixed(2)} · ${row.persona_key || "default"}`
          )
        );
        item.appendChild(main);
        if (row.status === "pending") {
          const ack = node("button", "ghost", "标记接管");
          ack.type = "button";
          let ackArmed = false;
          let ackTimer = null;
          ack.addEventListener("click", async () => {
            if (!ackArmed) {
              ackArmed = true;
              ack.textContent = "确认接管？";
              window.clearTimeout(ackTimer);
              ackTimer = window.setTimeout(() => {
                ackArmed = false;
                ack.textContent = "标记接管";
              }, 5000);
              return;
            }
            ackArmed = false;
            window.clearTimeout(ackTimer);
            try {
              await api("/intents/ack", { method: "POST", body: { id: row.id } });
              await loadTab("care");
              setStatus(consoleStatus, "已标记为已接管。", "ok");
            } catch (error) {
              setStatus(consoleStatus, `操作失败：${error.message || error}`, "bad");
            }
          });
          item.appendChild(ack);
        }
        list.appendChild(item);
      }
      if (!visible.length) {
        list.appendChild(emptyNote("这个分组还没有记录。"));
      }
    }

    panelBox.append(tabs, list);
    consoleBody.appendChild(
      panel(`关怀记录 · ${items.length} 条`, items.length ? panelBox : emptyNote("还没有主动关怀记录。它会在你安静一阵子后，挑个合适的时机开口。"))
    );
    consoleBody.appendChild(
      panel(
        "触发条件与边界",
        (() => {
          const box = node("div");
          for (const line of [
            "静默 ≥ 8 小时后才会进入候选；每日最多 1 条。",
            "静音时段默认 23:00–08:00，前后再放宽 30 分钟（quiet_fuzz_minutes），适配不固定作息。",
            "静音时段、精力门、未回复保护任一不通过就不发送。",
            "只回到原会话，不群发、不跨会话；发送后记录为 sent。",
            "pending 表示已生成但尚未发送，可手动标记接管。",
          ]) {
            box.appendChild(emptyNote(line));
          }
          return box;
        })()
      )
    );
    paint();
  }

  async function renderHealthTab() {
    const health = await api("/health");
    const db = health.db || {};
    consoleBody.appendChild(
      statTiles([
        ["数据库", db.ok ? "正常" : "异常"],
        ["归档队列", String(health.archive_queue ?? "–")],
        ["聚合进行中", String(health.aggregation_active ?? 0)],
        ["长期记忆", String(health.longterm?.items ?? "–")],
      ])
    );
    const info = node("div");
    const selfcheck = health.selfcheck || {};
    for (const item of selfcheck.items || []) {
      const row = node("div", "selfcheck-row");
      row.append(
        node("span", `badge ${item.level || "info"}`, item.level || "info"),
        node("strong", null, item.title || ""),
        node("span", null, item.detail || "")
      );
      info.appendChild(row);
    }
    const healthText = (selfcheck.items || [])
      .map((item) => `[${item.level}] ${item.title}: ${item.detail}`)
      .join("\n");
    consoleBody.appendChild(foldPanel("自检明细", info, { copyText: healthText }));
    const meta = node("div");
    for (const [key, value] of [
      ["数据库路径", db.path || "–"],
      ["大小", db.size_bytes ? `${(db.size_bytes / 1024).toFixed(1)} KB` : "–"],
      ["表数量", db.tables ?? "–"],
    ]) {
      const line = node("div", "relation-line");
      line.append(node("span", null, key), node("strong", null, value));
      meta.appendChild(line);
    }
    consoleBody.appendChild(panel("存储", meta));
  }

  // ------------------------------------------------------------------ 已登录
  enterSpace.addEventListener("click", () => showConsole());
  if (summaryRefresh) {
    summaryRefresh.addEventListener("click", () => loadSpace());
  }
  consoleRefresh.addEventListener("click", () => loadTab(activeTab));
  consoleBack.addEventListener("click", () => {
    showAuthed(state.username);
    loadSpace();
  });
  for (const button of consoleNav.querySelectorAll("button")) {
    button.addEventListener("click", () => switchTab(button.dataset.tab));
  }
  async function doLogout() {
    try {
      await api("/auth/logout", {
        method: "POST",
        body: { token: readToken() },
      });
    } catch (error) {
      // 即使请求失败也回到登录页；会话可能已失效。
    }
    clearToken();
    state = { registered: true, authenticated: false, username: state.username };
    identity.value = state.username || "";
    password.value = "";
    showLogin({ prefill: state.username, message: "已退出登录。" });
  }

  logout.addEventListener("click", () => doLogout());
  consoleLogout.addEventListener("click", () => doLogout());

  // ------------------------------------------------------------------ 找回密码
  $("forgot").addEventListener("click", (event) => {
    event.preventDefault();
    setStatus(
      status,
      "账户无法自助找回密码。请让管理员执行 /ctm reset-auth 后重新注册。"
    );
  });

  // ------------------------------------------------------------------ 首屏
  (async function boot() {
    try {
      const data = await api("/auth/status", {
        params: readToken() ? { token: readToken() } : null,
      });
      state = {
        registered: Boolean(data.registered),
        authenticated: Boolean(data.authenticated),
        username: String(data.username || ""),
      };
      if (state.authenticated) {
        showAuthed(state.username);
        loadSpace();
      } else if (state.registered) {
        showLogin({
          prefill: state.username,
          message: state.username ? "欢迎回来。" : "",
        });
      } else {
        showOnboarding(1);
      }
    } catch (error) {
      console.error("CTM auth status failed:", error);
      showBootError(
        `无法读取账户状态：${error && error.message ? error.message : "未知错误"}。
         请刷新页面；仍失败请从 AstrBot 面板的「插件 → 与你的记忆相伴 → 页面」重新打开。`
      );
    }
  })();
})();
