// 与你的记忆相伴 · 登录页交互
//
// 这是一个纯前端演示页：不发送任何网络请求，也不接触真实凭据。
// 放在 AstrBot 插件页里时，面板自身仍负责真正的登录鉴权。
// 所有文本都用 textContent/固定文案，不把用户输入拼进 HTML。

(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const form = $("login-form");
  const identity = $("identity");
  const password = $("password");
  const reveal = $("reveal");
  const submit = $("submit");
  const status = $("status");
  const identityField = document.querySelector('[data-field="identity"]');
  const passwordField = document.querySelector('[data-field="password"]');
  const identityError = $("identity-error");
  const passwordError = $("password-error");
  const submitLabel = submit.querySelector(".submit-label");
  const spinner = submit.querySelector(".spinner");

  let busy = false;

  function setStatus(text, kind = "") {
    status.textContent = text || "";
    status.classList.toggle("show", Boolean(text));
    status.classList.remove("ok", "bad");
    if (kind) status.classList.add(kind);
  }

  function setFieldError(field, node, message) {
    const invalid = Boolean(message);
    field.classList.toggle("invalid", invalid);
    node.textContent = message || "";
    const input = field.querySelector("input");
    if (input) input.setAttribute("aria-invalid", invalid ? "true" : "false");
  }

  function shake(node) {
    node.classList.remove("shake");
    // 强制回流，确保重复触发时动画能重播。
    void node.offsetWidth;
    node.classList.add("shake");
  }

  function validateIdentity() {
    const value = identity.value.trim();
    if (!value) return "请输入邮箱或用户名。";
    if (value.length < 2) return "至少 2 个字符。";
    if (value.includes("@") && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value)) {
      return "邮箱格式看起来不对。";
    }
    return "";
  }

  function validatePassword() {
    const value = password.value;
    if (!value) return "请输入密码。";
    if (value.length < 4) return "密码至少 4 位。";
    return "";
  }

  function validateAll() {
    const identityMessage = validateIdentity();
    const passwordMessage = validatePassword();
    setFieldError(identityField, identityError, identityMessage);
    setFieldError(passwordField, passwordError, passwordMessage);
    if (identityMessage) {
      shake(identityField.querySelector(".control"));
      identity.focus();
    } else if (passwordMessage) {
      shake(passwordField.querySelector(".control"));
      password.focus();
    }
    return !identityMessage && !passwordMessage;
  }

  function setBusy(value) {
    busy = value;
    submit.disabled = value;
    submit.classList.toggle("loading", value);
    spinner.hidden = !value;
    submitLabel.textContent = value ? "正在进入…" : "进入记忆空间";
    form.setAttribute("aria-busy", value ? "true" : "false");
  }

  function fakeSignIn() {
    // 演示用：固定 900ms 后成功；真实登录由 AstrBot 面板负责。
    return new Promise((resolve) => window.setTimeout(resolve, 900));
  }

  // 密码显隐
  reveal.addEventListener("click", () => {
    const show = password.type === "password";
    password.type = show ? "text" : "password";
    reveal.setAttribute("aria-pressed", show ? "true" : "false");
    reveal.setAttribute("aria-label", show ? "隐藏密码" : "显示密码");
    const open = reveal.querySelector(".eye.open");
    const closed = reveal.querySelector(".eye.closed");
    if (open) open.hidden = show;
    if (closed) closed.hidden = !show;
    password.focus();
  });

  // 输入时清除对应错误，减少"红一片"的压迫感。
  identity.addEventListener("input", () => {
    if (identityField.classList.contains("invalid")) {
      const message = validateIdentity();
      if (!message) setFieldError(identityField, identityError, "");
    }
    if (status.classList.contains("bad")) setStatus("");
  });

  password.addEventListener("input", () => {
    if (passwordField.classList.contains("invalid")) {
      const message = validatePassword();
      if (!message) setFieldError(passwordField, passwordError, "");
    }
    if (status.classList.contains("bad")) setStatus("");
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy) return;
    setStatus("");
    if (!validateAll()) {
      setStatus("请先补全登录信息。", "bad");
      return;
    }
    setBusy(true);
    try {
      await fakeSignIn();
      // 成功态：保留禁用，避免重复提交；停掉 spinner，换完成文案。
      submit.classList.remove("loading");
      spinner.hidden = true;
      submitLabel.textContent = "已登录";
      setStatus("登录成功，正在进入你的记忆空间…", "ok");
    } catch (error) {
      setStatus("登录失败，请稍后再试。", "bad");
      setBusy(false);
    }
  });

  // 演示链接：给出明确反馈，避免点了没反应。
  const demoLinks = [
    ["forgot", "演示页未接入找回密码；真实环境由 AstrBot 账号体系处理。"],
    ["request-access", "演示页未接入申请流程；内测请通过插件仓库联系作者。"],
  ];
  for (const [id, message] of demoLinks) {
    const node = $(id);
    if (!node) continue;
    node.addEventListener("click", (event) => {
      event.preventDefault();
      setStatus(message);
    });
  }

  for (const button of document.querySelectorAll("[data-sso]")) {
    button.addEventListener("click", () => {
      const label = button.getAttribute("data-sso");
      setStatus(
        label === "github"
          ? "演示页未接入 GitHub OAuth。"
          : "已检测到 AstrBot 面板；真实登录请使用面板账号。"
      );
    });
  }
})();
