// 与你的记忆相伴 · 登录 / 首次引导
//
// 纯前端演示：
// - 第一次进入（本地没有账户）自动展示 3 步新手教程，引导创建「用户名 + 密码」账户；
// - 账户只存 localStorage（用户名 + SHA-256 哈希），不绑定邮箱、不发任何网络请求；
// - 真实鉴权仍由 AstrBot 面板负责，这里的账户只代表"这台设备上的记忆空间"。

(() => {
  "use strict";

  const ACCOUNT_KEY = "ctm.local_account";
  const SKIP_KEY = "ctm.onboard_skipped";
  const $ = (id) => document.getElementById(id);
  const root = document.documentElement;

  const loginCard = $("login-card");
  const onboardCard = $("onboard-card");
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

  let account = loadAccount();
  let busy = false;

  // ------------------------------------------------------------------ 存储
  function loadAccount() {
    try {
      const raw = localStorage.getItem(ACCOUNT_KEY);
      if (!raw) return null;
      const data = JSON.parse(raw);
      if (!data || typeof data.username !== "string" || typeof data.hash !== "string") {
        return null;
      }
      return data;
    } catch (error) {
      return null;
    }
  }

  function saveAccount(value) {
    account = value;
    try {
      localStorage.setItem(ACCOUNT_KEY, JSON.stringify(value));
      sessionStorage.removeItem(SKIP_KEY);
    } catch (error) {
      // 隐私模式可能禁用存储；内存账户仍可完成本次演示。
    }
  }

  async function hashPassword(text) {
    const value = String(text || "");
    try {
      if (window.crypto && window.crypto.subtle && window.TextEncoder) {
        const buffer = await window.crypto.subtle.digest(
          "SHA-256",
          new TextEncoder().encode(value)
        );
        return Array.from(new Uint8Array(buffer))
          .map((byte) => byte.toString(16).padStart(2, "0"))
          .join("");
      }
    } catch (error) {
      // 非安全上下文（例如某些 file:// 环境）退回轻量哈希，仅用于演示。
    }
    let hash = 0x811c9dc5;
    for (let index = 0; index < value.length; index += 1) {
      hash ^= value.charCodeAt(index);
      hash = Math.imul(hash, 0x01000193);
    }
    return `fnv1a-${(hash >>> 0).toString(16).padStart(8, "0")}`;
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

  // ------------------------------------------------------------------ 模式切换
  function showLogin({ prefill = "", message = "", kind = "" } = {}) {
    root.dataset.visitor = "returning";
    if (prefill) identity.value = prefill;
    setStatus(status, message, kind);
    if (prefill) {
      password.value = "";
      password.focus();
    }
  }

  function showOnboarding(step = 1) {
    root.dataset.visitor = "first";
    goStep(step);
  }

  function goStep(step) {
    stepNodes.forEach((node) => {
      node.hidden = Number(node.dataset.step) !== Number(step);
    });
    dotNodes.forEach((dot) => {
      dot.classList.toggle(
        "is-active",
        Number(dot.dataset.stepDot) <= Number(step)
      );
    });
    if (Number(step) === 1) {
      onboardNext.focus({ preventScroll: true });
    } else if (Number(step) === 2) {
      newUsername.focus({ preventScroll: true });
    } else {
      onboardLogin.focus({ preventScroll: true });
    }
  }

  // 防止个别宿主页面的 CSS 覆盖 hidden。
  const styleGuard = document.createElement("style");
  styleGuard.textContent = "[hidden]{display:none !important}";
  document.head.appendChild(styleGuard);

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
    if (!password.value) return "请输入密码。";
    return "";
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

  // 输入即清除对应错误，避免"红一片"。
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

    submit.disabled = true;
    submit.classList.add("loading");
    spinner.hidden = false;
    submitLabel.textContent = "正在验证…";

    try {
      await new Promise((resolve) => window.setTimeout(resolve, 520));
      const inputName = identity.value.trim();
      if (account) {
        const sameName =
          inputName.toLowerCase() === account.username.toLowerCase();
        const samePassword =
          (await hashPassword(password.value)) === account.hash;
        if (!sameName || !samePassword) {
          throw new Error("invalid-credentials");
        }
        setStatus(status, `欢迎回来，${account.username}。正在进入记忆空间…`, "ok");
      } else {
        // 没有本地账户（例如跳过了教程）：保持演示可用，并提示去创建。
        setStatus(
          status,
          "演示模式：这台设备还没有本地账户，可点下方「跟着教程创建账户」。",
          "ok"
        );
      }
      submit.classList.remove("loading");
      spinner.hidden = true;
      submitLabel.textContent = "已登录";
    } catch (error) {
      submit.disabled = false;
      submit.classList.remove("loading");
      spinner.hidden = true;
      submitLabel.textContent = "进入记忆空间";
      setStatus(status, "用户名或密码不正确。", "bad");
      setFieldError(identityField, identityError, "用户名或密码不正确。");
      shake(loginCard);
      password.value = "";
      password.focus();
    }
  });

  // ------------------------------------------------------------------ 创建账户
  createForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy) return;
    setStatus(createStatus, "");

    if (account) {
      setStatus(
        createStatus,
        "这台设备已经创建过账户了，请直接登录。",
        "bad"
      );
      return;
    }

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
      const hash = await hashPassword(newPassword.value);
      saveAccount({
        username: newUsername.value.trim(),
        hash,
        created_at: Date.now(),
      });
      createForm.reset();
      setCreateBusy(false);
      goStep(3);
    } catch (error) {
      setCreateBusy(false);
      setStatus(createStatus, "创建失败：浏览器不允许保存本地数据。", "bad");
    }
  });

  // ------------------------------------------------------------------ 新手教程导航
  onboardNext.addEventListener("click", () => goStep(2));
  onboardBack.addEventListener("click", () => goStep(1));
  onboardSkip.addEventListener("click", () => {
    try {
      sessionStorage.setItem(SKIP_KEY, "1");
    } catch (error) {
      // 忽略
    }
    showLogin();
  });
  onboardLogin.addEventListener("click", () => {
    showLogin({
      prefill: account ? account.username : "",
      message: account
        ? "账户已创建，输入密码即可登录。"
        : "账户已创建（仅本次会话）。",
      kind: "ok",
    });
    password.focus();
  });

  $("start-onboarding").addEventListener("click", (event) => {
    event.preventDefault();
    if (account) {
      setStatus(status, "这台设备已有账户；如需重新创建，请先清空浏览器站点数据。");
      return;
    }
    showOnboarding(1);
  });

  // ------------------------------------------------------------------ 演示链接
  $("forgot").addEventListener("click", (event) => {
    event.preventDefault();
    setStatus(
      status,
      account
        ? "本地账户无法找回密码：清空本站点数据后可重新创建。"
        : "还没有本地账户，先跟着教程创建一个吧。"
    );
  });

  for (const button of document.querySelectorAll("[data-sso]")) {
    button.addEventListener("click", () => {
      const label = button.getAttribute("data-sso");
      setStatus(
        status,
        label === "github"
          ? "演示页未接入 GitHub OAuth。"
          : "已检测到 AstrBot 面板；真实登录请使用面板账号。"
      );
    });
  }

  // ------------------------------------------------------------------ 首屏
  if (account) {
    showLogin({ prefill: account.username, message: "欢迎回来。" });
  } else if (root.dataset.visitor === "first") {
    showOnboarding(1);
  } else {
    // 用户在本会话点过"稍后再说"：先给登录页，不重复弹教程。
    showLogin();
  }
})();
