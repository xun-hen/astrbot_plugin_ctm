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

  // ------------------------------------------------------------------ 已登录
  enterSpace.addEventListener("click", () => loadSpace());
  logout.addEventListener("click", async () => {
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
  });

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
