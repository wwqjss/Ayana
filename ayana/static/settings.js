/* Unified settings center: one shell, explicit scope and live server state. */
const settingsState = {
  opened: false, page: "model", generation: 0, dirty: false, busy: false,
  returnFocus: null, promptKey: "investigation", dirtyMessage: "", notificationScope: null,
};
const settingsSections = [
  { key: "model", label: "模型", icon: "◈", admin: true },
  { key: "profile", label: "个人资料", icon: "○" },
  { key: "security", label: "双重验证", icon: "◇" },
  { key: "prompts", label: "提示词", icon: "≡", admin: true },
  { key: "skills", label: "技能", icon: "▦", admin: true },
  { key: "connections", label: "监控接入", icon: "⌁", admin: true },
  { key: "cloud", label: "云管 RAM", icon: "☁", admin: true },
  { key: "notifications", label: "通知渠道", icon: "◉", admin: true },
  { key: "about", label: "关于", icon: "ⓘ" },
];

function closeAccountMenu(restoreFocus = false) {
  const menu = $("account-menu"), button = $("account-menu-btn");
  if (menu) menu.classList.add("hidden");
  if (button) { button.setAttribute("aria-expanded", "false"); if (restoreFocus) button.focus(); }
}
function accountMenuItems() { return Array.from(($("account-menu") || document).querySelectorAll('[role="menuitem"]')); }
on("account-menu-btn", "click", () => {
  const menu = $("account-menu"), button = $("account-menu-btn");
  const opening = menu.classList.contains("hidden");
  menu.classList.toggle("hidden", !opening);
  button.setAttribute("aria-expanded", String(opening));
});
on("account-menu-btn", "keydown", (event) => {
  if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
  event.preventDefault();
  $("account-menu").classList.remove("hidden");
  $("account-menu-btn").setAttribute("aria-expanded", "true");
  const items = accountMenuItems(); (event.key === "ArrowUp" ? items[items.length - 1] : items[0])?.focus();
});
on("account-menu", "keydown", (event) => {
  const items = accountMenuItems(), index = items.indexOf(document.activeElement);
  if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
    event.preventDefault();
    const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : (index + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
    items[next]?.focus();
  }
  if (event.key === "Escape") { event.preventDefault(); closeAccountMenu(true); }
});
document.addEventListener("click", (event) => {
  const menu = $("account-menu"), button = $("account-menu-btn");
  if (menu && !menu.contains(event.target) && button && !button.contains(event.target)) closeAccountMenu();
});

function settingsDescription(text) { return el("p", { class: "settings-description", text }); }
function settingsCard(title, description = "") {
  const card = el("section", { class: "settings-card" });
  if (title) card.appendChild(el("h3", { text: title }));
  if (description) card.appendChild(settingsDescription(description));
  return card;
}
function settingsField(label, input, help = "") {
  return el("label", { class: "settings-field" }, [el("span", { text: label }), input, ...(help ? [el("small", { text: help })] : [])]);
}
function settingsInput(id, type = "text", value = "", extra = {}) { return el("input", { id, type, value, ...extra }); }
function settingsFeedback(text, error = false) {
  const node = $("settings-feedback");
  if (node) { node.className = error ? "settings-feedback error" : "settings-feedback settings-footer-note"; node.textContent = text; }
}
function settingsDirty(value, message = "") {
  settingsState.dirty = Boolean(value); settingsState.dirtyMessage = message;
  const node = $("settings-section-title"); if (node) node.dataset.dirty = String(Boolean(value));
}
function settingsBusy(value) {
  settingsState.busy = Boolean(value);
  document.querySelectorAll("#settings-nav button").forEach((button) => { button.disabled = settingsState.busy; });
  $("tab-settings")?.setAttribute("aria-busy", String(settingsState.busy));
}
function settingsAskDiscard(continuation) {
  showModal("放弃未保存的修改？", [settingsDescription(settingsState.dirtyMessage || "当前修改尚未保存，离开后将丢失。")]);
  const actions = $("modal").querySelector(".modal-card > .modal-actions");
  const cancel = el("button", { class: "btn", type: "button", text: "继续编辑", onclick: () => { $("modal").classList.add("hidden"); $("settings-content").focus(); } });
  const discard = el("button", { class: "btn settings-danger", type: "button", text: "放弃修改", onclick: () => {
    $("modal").classList.add("hidden"); settingsDirty(false); continuation();
  } });
  const close = $("modal-close"); if (close) close.classList.add("hidden");
  actions.appendChild(cancel); actions.appendChild(discard); cancel.focus();
}
function settingsCanLeave(continuation) {
  if (settingsState.busy) { settingsFeedback("操作正在进行，请等待结果。", true); return false; }
  if (settingsState.dirty) { settingsAskDiscard(continuation); return false; }
  return true;
}
function returnSettingsNotifications() {
  if (settingsState.notificationScope) settingsState.notificationScope.cleanup();
  settingsState.notificationScope = null;
  const content = $("settings-notification-content"), storage = $("settings-storage");
  if (content && storage && content.parentNode !== storage) {
    content.querySelectorAll("input, textarea").forEach((input) => {
      if (["checkbox", "radio"].includes(input.type)) input.checked = Boolean(input.defaultChecked);
      else input.value = input.defaultValue || "";
    });
    storage.appendChild(content);
  }
}
function settingsClearSensitive() {
  const content = $("settings-content");
  if (content) content.querySelectorAll('input[type="password"]').forEach((input) => { input.value = ""; });
  returnSettingsNotifications();
}
function closeSettings(force = false) {
  if (!settingsState.opened) return true;
  if (!force && !settingsCanLeave(() => closeSettings(true))) return false;
  settingsClearSensitive();
  settingsState.opened = false; settingsState.generation += 1;
  settingsDirty(false); settingsBusy(false);
  $("settings-content").innerHTML = ""; $("settings-actions").innerHTML = "";
  const back = settingsState.returnTab && settingsState.returnTab !== "settings" ? settingsState.returnTab : "overview";
  settingsState.returnTab = null;
  if (typeof activateTab === "function" && state.tab === "settings") activateTab(back, "");
  return true;
}
function buildSettingsNav(allowed) {
  const navigation = $("settings-nav");
  if (!navigation) return;
  navigation.innerHTML = "";
  allowed.forEach((item) => navigation.appendChild(el("button", {
    id: "settings-nav-" + item.key, type: "button", class: "settings-nav-item", "data-section": item.key,
    onclick: () => renderSettingsSection(item.key),
  }, [el("span", { class: "settings-nav-icon", text: item.icon, "aria-hidden": "true" }), el("span", { text: item.label })])));
}
async function enterSettingsTab(section = "") {
  if (!state.user) return;
  if (state.user.must_change_password) { showPasswordChange(true); return; }
  const allowed = settingsSections.filter((item) => !item.admin || state.user.is_admin);
  if (!allowed.length) return;
  if (!allowed.some((item) => item.key === section)) section = settingsState.opened ? settingsState.page : "model";
  if (!allowed.some((item) => item.key === section)) section = allowed[0].key;
  if (!settingsState.opened) {
    settingsState.returnTab = (state.tab !== "settings" ? state.tab : settingsState.returnTab) || "overview";
    settingsState.opened = true;
    buildSettingsNav(allowed);
  }
  return renderSettingsSection(section, true);
}
async function openSettings(section = "model") {
  closeAccountMenu();
  if (!state.user) return;
  if (state.user.must_change_password) { showPasswordChange(true); return; }
  const allowed = settingsSections.filter((item) => !item.admin || state.user.is_admin);
  if (!allowed.some((item) => item.key === section)) section = "profile";
  if (typeof activateTab === "function") {
    if (settingsState.opened && state.tab === "settings") return renderSettingsSection(section);
    activateTab("settings", section);
    return;
  }
  return enterSettingsTab(section);
}
window.enterSettingsTab = enterSettingsTab;
async function renderSettingsSection(section, confirmed = false) {
  const item = settingsSections.find((entry) => entry.key === section);
  if (!settingsState.opened || !item || (item.admin && !state.user?.is_admin)) return;
  if (!confirmed && !settingsCanLeave(() => renderSettingsSection(section, true))) return;
  settingsClearSensitive();
  const generation = ++settingsState.generation;
  settingsState.page = section; settingsDirty(false); settingsBusy(false);
  const content = $("settings-content"), footer = $("settings-actions");
  content.innerHTML = ""; footer.innerHTML = "";
  $("settings-section-title").textContent = item.label;
  document.querySelectorAll("#settings-nav button").forEach((button) => {
    const selected = button.dataset.section === section;
    button.classList.toggle("active", selected); button.setAttribute("aria-current", selected ? "page" : "false");
    if (selected && typeof button.scrollIntoView === "function") button.scrollIntoView({ block: "nearest", inline: "nearest" });
  });
  const feedback = el("p", { id: "settings-feedback", class: "settings-feedback settings-footer-note", "aria-live": "polite" });
  const actions = el("div", { class: "settings-toolbar" });
  footer.appendChild(feedback); footer.appendChild(actions);
  const active = () => settingsState.opened && settingsState.generation === generation && settingsState.page === section;
  const context = {
    active, actions, root: content,
    setDirty: (value, message = "") => { if (active()) settingsDirty(value, message); },
    setBusy: (value) => { if (active()) settingsBusy(value); },
    feedback: (text, error = false) => { if (active()) settingsFeedback(text, error); },
    button: (text, callback, primary = false) => {
      const button = el("button", { class: primary ? "btn primary" : "btn", type: "button", text, onclick: async () => {
        if (!active() || settingsState.busy) return;
        button.disabled = true;
        try { await callback(button); } catch (_) { if (active()) settingsFeedback("请求未完成，请重试。", true); }
        finally { if (active()) button.disabled = false; }
      } });
      actions.appendChild(button); return button;
    },
  };
  content.appendChild(settingsDescription("正在加载…"));
  try {
    const renderers = { model: settingsModel, profile: settingsProfile, security: settingsSecurity, prompts: settingsPrompts, skills: settingsSkills, connections: settingsConnections, cloud: settingsCloud, notifications: settingsNotifications, about: settingsAbout };
    await renderers[section](context);
  } catch (_) {
    if (active()) { content.innerHTML = ""; content.appendChild(settingsDescription("内容暂时无法加载，请重试。")); settingsFeedback("加载失败，请检查连接或重新登录。", true); }
  }
  if (active()) { content.scrollTop = 0; }
}
on("notify-settings-open", "click", () => openSettings("notifications"));
window.addEventListener("beforeunload", (event) => {
  if (settingsState.opened && (settingsState.dirty || settingsState.busy)) { event.preventDefault(); event.returnValue = ""; }
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && settingsState.opened) {
    if (!$("modal").classList.contains("hidden")) return;
    event.preventDefault(); closeSettings(); return;
  }
  if (event.key === "Escape") closeAccountMenu(true);
  if (event.key !== "Tab" || $("modal").classList.contains("hidden")) return;
  const overlay = $("modal");
  const focusable = Array.from(overlay.querySelectorAll('button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex="0"]')).filter((node) => node.getClientRects().length > 0 && !node.closest(".hidden"));
  if (!focusable.length) { event.preventDefault(); return; }
  const first = focusable[0], last = focusable[focusable.length - 1];
  if (event.shiftKey && (document.activeElement === first || !overlay.contains(document.activeElement))) { event.preventDefault(); last.focus(); }
  else if (!event.shiftKey && (document.activeElement === last || !overlay.contains(document.activeElement))) { event.preventDefault(); first.focus(); }
});

async function settingsModel(context) {
  context.root.innerHTML = "";
  context.root.appendChild(settingsDescription(state.agentMode === "lite"
    ? "当前为轻量后台值班模式。这里只配置模型连接，后台自动处理告警；不提供聊天或交互终端。"
    : "MiMoCode 用于事件调查与自治决策。这里显示当前生效的模型连接，密钥不会回填。"));
  const host = el("div", { id: "settings-model-host", class: "settings-section" }); context.root.appendChild(host);
  await openMimoAdmin(host, context);
  if (!context.active()) return;
  context.root.appendChild(el("details", { class: "settings-detail" }, [
    el("summary", { text: "Agent 工具连接" }),
    settingsDescription(state.agentMode === "lite"
      ? "轻量 Agent 复用 Ayana 运维工具，实际执行使用默认 SSH 账号组，并保留执行台账和恢复检查。"
      : "Ayana 在模型会话启动时自动连接 MCP，并绑定当前事件数据库。可在会话中通过配置工具管理检查和通知；实际执行使用当前会话选定的 SSH 账号组。"),
  ]));
}

async function settingsProfile(context) {
  const reply = await api("/api/me"); if (!context.active()) return;
  if (!reply?.ok) throw new Error("auth_required");
  state.user = reply.user; if (reply.csrf_token) state.csrf = reply.csrf_token;
  context.root.innerHTML = "";
  const account = settingsCard("账号信息");
  account.appendChild(el("div", { class: "settings-row" }, [el("span", { text: "用户名" }), el("strong", { text: state.user.username || "" })]));
  account.appendChild(el("div", { class: "settings-row" }, [el("span", { text: "角色" }), el("span", { class: "settings-badge", text: state.user.is_admin ? "管理员" : "成员" })]));
  context.root.appendChild(account);
  const card = settingsCard("修改密码", "密码至少 10 位。修改成功后需要使用新密码重新登录。"), form = el("form", { class: "form-col" });
  const current = settingsInput("profile-current-password", "password", "", { autocomplete: "current-password", required: true });
  const password = settingsInput("profile-new-password", "password", "", { autocomplete: "new-password", minlength: 10, required: true });
  const confirm = settingsInput("profile-confirm-password", "password", "", { autocomplete: "new-password", minlength: 10, required: true });
  form.appendChild(settingsField("当前密码", current)); form.appendChild(settingsField("新密码", password)); form.appendChild(settingsField("确认新密码", confirm));
  [current, password, confirm].forEach((input) => input.addEventListener("input", () => context.setDirty(true)));
  card.appendChild(form); context.root.appendChild(card);
  const save = async () => {
    if (settingsState.busy || !context.active()) return;
    if (!current.value) { context.feedback("请输入当前密码。", true); return; }
    if (password.value.length < 10) { context.feedback("新密码至少 10 位。", true); return; }
    if (password.value !== confirm.value) { context.feedback("两次输入的新密码不一致。", true); return; }
    context.setBusy(true);
    try {
      const result = await api("/api/password", { method: "POST", body: JSON.stringify({ old_password: current.value, new_password: password.value, confirm_password: confirm.value }) });
      if (!context.active()) return;
      if (!result?.ok) { context.feedback(result?.message || "修改密码失败。", true); return; }
      current.value = password.value = confirm.value = "";
      closeSettings(true); state.user = null; state.csrf = ""; state.pendingLogin = null; showLogin();
      if ($("login-error")) $("login-error").textContent = "密码已修改，请使用新密码登录。";
    } finally { context.setBusy(false); }
  };
  form.addEventListener("submit", (event) => { event.preventDefault(); save().catch(() => context.feedback("请求未完成，请重试。", true)); });
  context.button("修改密码", save, true);
}

async function settingsSecurity(context) {
  const reply = await api("/api/me"); if (!context.active()) return;
  if (!reply?.ok) throw new Error("auth_required");
  state.user = reply.user; if (reply.csrf_token) state.csrf = reply.csrf_token;
  context.root.innerHTML = "";
  let enabled = Boolean(state.user.totp_enabled);
  const card = settingsCard("认证器验证", "使用认证器 App 扫描二维码，登录时输入每 30 秒更新的六位动态验证码（TOTP）。"), badgeNode = el("span", { class: "settings-badge", text: enabled ? "已启用" : "未启用" });
  card.appendChild(badgeNode);
  const password = settingsInput("security-password", "password", "", { autocomplete: "current-password" });
  const otp = settingsInput("security-otp", "text", "", { autocomplete: "one-time-code", inputmode: "numeric", maxlength: 6, placeholder: "6 位动态码" });
  card.appendChild(settingsField("当前密码", password, enabled ? "更换或关闭验证时必填。" : "首次绑定可留空。"));
  card.appendChild(settingsField("当前动态码", otp, "已启用双重验证时填写。"));
  [password, otp].forEach((input) => input.addEventListener("input", () => context.setDirty(true)));
  const setupArea = el("div", { id: "security-setup", class: "settings-section" });
  context.root.appendChild(card); context.root.appendChild(setupArea);
  const start = async () => {
    context.setBusy(true);
    try {
      const result = await api("/api/totp/setup", { method: "POST", body: JSON.stringify({ password: password.value, totp: otp.value.trim() }) });
      if (!context.active()) return;
      if (!result?.ok) { context.feedback(result?.message || "绑定未完成，请检查密码和验证码。", true); return; }
      setupArea.innerHTML = "";
      const setup = settingsCard("绑定认证器", "用认证器 App 扫码，随后输入新认证器生成的六位验证码。尚未确认前不会启用。"), qr = el("div", { class: "settings-qr" });
      try { qr.innerHTML = window.QR.toSvg(window.QR.encode(result.otpauth, 4), 4); }
      catch (_) { qr.textContent = "二维码暂时无法显示，可使用下方密钥手动添加。"; }
      setup.appendChild(qr);
      const secret = el("details", { class: "settings-detail" }, [el("summary", { text: "手动添加密钥" }), el("code", { text: result.secret || "" })]); setup.appendChild(secret);
      const code = settingsInput("security-confirm-code", "text", "", { inputmode: "numeric", maxlength: 6, autocomplete: "one-time-code", placeholder: "新认证器的验证码" });
      setup.appendChild(settingsField("确认验证码", code));
      const confirm = el("button", { class: "btn primary", type: "button", text: "确认启用", onclick: async () => {
        if (!context.active() || settingsState.busy) return;
        if (!/^\d{6}$/.test(code.value.trim())) { context.feedback("请输入六位验证码。", true); return; }
        context.setBusy(true); confirm.disabled = true;
        try {
          const verified = await api("/api/totp/confirm", { method: "POST", body: JSON.stringify({ code: code.value.trim(), password: password.value }) });
          if (!context.active()) return;
          if (!verified?.ok) { context.feedback(verified?.message || "验证码未通过。", true); return; }
          if (verified.csrf_token) state.csrf = verified.csrf_token;
          enabled = true; state.user.totp_enabled = true; badgeNode.textContent = "已启用";
          password.value = otp.value = code.value = ""; setupArea.innerHTML = "";
          const recovery = settingsCard("保存恢复码", "认证器丢失时可使用恢复码登录，每个恢复码只能使用一次。恢复码仅显示这一次。"), codes = el("pre", { id: "security-recovery-codes", class: "settings-detail", text: (verified.recovery_codes || []).join("\n") });
          recovery.appendChild(codes);
          const acknowledged = settingsInput("security-recovery-saved", "checkbox");
          acknowledged.addEventListener("change", () => context.setDirty(!acknowledged.checked, "恢复码仅显示一次。请保存后再离开。"));
          recovery.appendChild(el("label", { class: "chk" }, [acknowledged, document.createTextNode("我已妥善保存恢复码")]));
          setupArea.appendChild(recovery); context.actions.innerHTML = ""; context.setDirty(true, "恢复码仅显示一次。请保存后再离开。");
          context.feedback("双重验证已启用，请保存恢复码。");
        } catch (_) { context.feedback("请求未完成，请重试。", true); }
        finally { context.setBusy(false); if (context.active()) confirm.disabled = false; }
      } });
      context.actions.innerHTML = ""; context.actions.appendChild(confirm); setupArea.appendChild(setup);
      context.setDirty(true, "认证器绑定尚未确认，离开后需重新开始绑定。"); context.feedback("请用新认证器完成确认。");
    } finally { context.setBusy(false); }
  };
  context.button(enabled ? "更换认证器" : "绑定认证器", start, true);
  if (enabled) {
    const disable = context.button("关闭双重验证", async () => {
      context.setBusy(true);
      try {
        const result = await api("/api/totp/disable", { method: "POST", body: JSON.stringify({ password: password.value, totp: otp.value.trim() }) });
        if (!context.active()) return;
        if (!result?.ok) { context.feedback(result?.message || "关闭失败，请检查密码和验证码。", true); return; }
        if (result.csrf_token) state.csrf = result.csrf_token;
        state.user.totp_enabled = false; password.value = otp.value = ""; context.setDirty(false);
        await renderSettingsSection("security", true); settingsFeedback("双重验证已关闭。");
      } finally { context.setBusy(false); }
    }); disable.classList.add("settings-danger");
  }
}

async function settingsPrompts(context) {
  const reply = await api("/api/settings/prompts"); if (!context.active()) return;
  if (!reply?.ok) throw new Error("prompts_unavailable");
  const items = reply.items || [], currentItem = items.find((item) => item.key === settingsState.promptKey) || items[0];
  context.root.innerHTML = "";
  context.root.appendChild(settingsDescription("编辑调查、处置提示词与运维软约束。保存后供下一次模型调用使用，当前已开始的调用保持原内容。实际执行权限由所选 SSH 账号决定，执行审计与未知结果保护仍由系统控制。"));
  if (!currentItem) { context.root.appendChild(settingsDescription("暂无可编辑提示词。")); return; }
  settingsState.promptKey = currentItem.key;
  const tabs = el("div", { class: "settings-tabs", "aria-label": "提示词类型" });
  items.forEach((item) => tabs.appendChild(el("button", { class: "btn" + (item.key === currentItem.key ? " settings-selected" : ""), type: "button", text: item.label, onclick: () => {
    if (!settingsCanLeave(() => { settingsState.promptKey = item.key; renderSettingsSection("prompts", true); })) return;
    settingsState.promptKey = item.key; renderSettingsSection("prompts", true);
  } })));
  context.root.appendChild(tabs);
  const card = settingsCard(currentItem.label), current = currentItem.current || {};
  card.appendChild(el("p", { class: "settings-description", text: current.is_default || !current.id ? "当前使用系统默认版本" : `当前版本 v${current.version} · ${current.created_by || "管理员"}` }));
  const text = el("textarea", { id: "settings-prompt-text", class: "settings-prompt-editor", rows: 14, spellcheck: "false", text: current.text || "" }), note = settingsInput("settings-prompt-note", "text", "", { maxlength: 300, placeholder: "本次调整的用途" });
  [text, note].forEach((input) => input.addEventListener("input", () => context.setDirty(true)));
  card.appendChild(settingsField("内容", text)); card.appendChild(settingsField("变更说明", note)); context.root.appendChild(card);
  context.button("保存并生效", async () => {
    if (!text.value.trim()) { context.feedback("提示词内容不能为空。", true); return; }
    context.setBusy(true);
    try {
      const saved = await api("/api/settings/prompts", { method: "POST", body: JSON.stringify({ key: currentItem.key, text: text.value, change_note: note.value.trim() }) });
      if (!context.active()) return;
      if (!saved?.ok) { context.feedback(saved?.message || "保存失败。", true); return; }
      context.setDirty(false); await renderSettingsSection("prompts", true); settingsFeedback("已保存，下一次模型调用使用新版本。");
    } finally { context.setBusy(false); }
  }, true);
  const versions = settingsCard("历史版本", "恢复会创建新的生效版本，保留原有历史。"), select = el("select", { id: "settings-prompt-version" });
  select.appendChild(el("option", { value: "0", text: "系统默认版本" }));
  (currentItem.versions || []).forEach((version) => select.appendChild(el("option", { value: String(version.id), text: `v${version.version}${version.active ? " · 当前生效" : ""} · ${version.change_note || version.created_by || "历史版本"}` })));
  versions.appendChild(settingsField("恢复至", select));
  versions.appendChild(el("button", { class: "btn", type: "button", text: "恢复此版本", onclick: async () => {
    if (settingsState.busy || !context.active()) return;
    const restore = async () => {
      context.setBusy(true);
      try {
        const restored = await api("/api/settings/prompts/restore", { method: "POST", body: JSON.stringify({ key: currentItem.key, version_id: Number(select.value || 0) }) });
        if (!context.active()) return;
        if (!restored?.ok) { context.feedback(restored?.message || "恢复失败。", true); return; }
        context.setDirty(false); await renderSettingsSection("prompts", true); settingsFeedback("已恢复，下一次模型调用生效。");
      } catch (_) { context.feedback("恢复未完成，请重试。", true); }
      finally { context.setBusy(false); }
    };
    if (settingsCanLeave(restore)) await restore();
  } }));
  context.root.appendChild(versions);
}

async function settingsSkills(context) {
  const reply = await api("/api/settings/skills"); if (!context.active()) return;
  if (!reply?.ok) throw new Error("skills_unavailable");
  context.root.innerHTML = "";
  context.root.appendChild(settingsDescription(reply.message || "展示 MiMoCode 服务账户和当前运行目录中实际发现的技能。"));
  const items = reply.items || [], summary = settingsCard("技能列表", `已发现 ${items.length} 项。发现状态与实际会话加载状态分别展示。`);
  if (!items.length) summary.appendChild(el("div", { class: "settings-empty", text: "当前扫描位置未发现技能。" }));
  items.forEach((item) => {
    const card = el("article", { class: "settings-skill" });
    card.appendChild(el("h4", { text: item.name || item.id || "未命名技能" }));
    if (item.description) card.appendChild(settingsDescription(item.description));
    card.appendChild(el("span", { class: "settings-badge", text: item.loaded === true ? "已确认加载" : item.loaded === false ? "未加载" : "已发现 · 加载状态待确认" }));
    card.appendChild(el("details", { class: "settings-detail" }, [el("summary", { text: "来源与位置" }), el("p", { text: item.source || "MiMoCode" }), el("code", { text: item.path || "" })]));
    summary.appendChild(card);
  });
  context.root.appendChild(summary);
  const roots = el("details", { class: "settings-detail" }, [el("summary", { text: "查看扫描位置" })]);
  (reply.roots || []).forEach((root) => roots.appendChild(el("p", { class: "settings-description", text: `${root.source || ""} · ${root.exists ? "存在" : "未创建"} · ${root.path || ""}` })));
  context.root.appendChild(roots);
  context.button("刷新列表", () => renderSettingsSection("skills", true));
}

async function settingsConnections(context) {
  const reply = await api("/api/settings/global"); if (!context.active()) return;
  if (!reply?.ok) throw new Error("connections_unavailable");
  context.root.innerHTML = "";
  context.root.appendChild(settingsDescription("配置 Prometheus 与 Alertmanager，接入指标和告警。通知发送目标请在左侧「通知渠道」中管理。"));
  const card = settingsCard("监控接入"), prom = settingsInput("settings-prometheus-url", "url", reply.prometheus_url || ""), am = settingsInput("settings-alertmanager-url", "url", reply.alertmanager_url || "");
  card.appendChild(settingsField("Prometheus 地址", prom)); card.appendChild(settingsField("Alertmanager 地址", am));
  card.appendChild(el("p", { class: "settings-status " + (reply.prometheus_ok ? "ok" : "error"), text: reply.prometheus_ok ? "Prometheus 连接正常" : reply.prometheus_error || "连接失败，请检查监控地址和服务状态后重试。" }));
  [prom, am].forEach((input) => input.addEventListener("input", () => context.setDirty(true)));
  context.root.appendChild(card);
  context.button("保存监控接入", async () => {
    context.setBusy(true);
    prom.disabled = true; am.disabled = true;
    try {
      const saved = await api("/api/settings/global", { method: "POST", body: JSON.stringify({ prometheus_url: prom.value.trim(), alertmanager_url: am.value.trim() }) });
      if (!context.active()) return;
      if (!saved?.ok) { context.feedback(saved?.message || "保存失败。", true); return; }
      context.setDirty(false);
      const refreshed = renderSettingsSection("connections", true), refreshedGeneration = settingsState.generation;
      await refreshed;
      if (settingsState.opened && settingsState.page === "connections" && settingsState.generation === refreshedGeneration) settingsFeedback("监控接入已保存。");
    } finally { prom.disabled = false; am.disabled = false; context.setBusy(false); }
  }, true);
  context.button("检测已保存地址", () => renderSettingsSection("connections"));
}

async function settingsNotifications(context) {
  context.root.innerHTML = "";
  context.root.appendChild(settingsDescription("管理告警与消息的发送目标。每个渠道分别保存；发送测试会向已配置的目标实际发送消息。"));
  const host = el("div", { class: "settings-notification-host" }); context.root.appendChild(host);
  host.appendChild(settingsDescription("正在加载通知渠道…"));
  const node = $("settings-notification-content");
  if (!node) throw new Error("notification_manager_unavailable");
  context.button("刷新渠道", () => renderSettingsSection("notifications"));
  try {
    if (typeof loadNotifyKinds === "function") await loadNotifyKinds();
    if (!context.active()) return;
    if (typeof fillNotifyMethods === "function") fillNotifyMethods();
    if (typeof toggleNotifyKind === "function") toggleNotifyKind();
    host.innerHTML = ""; host.appendChild(node);
    const edited = () => context.setDirty(true, "通知渠道还有未保存的输入，离开后草稿会被清除。");
    node.addEventListener("input", edited); node.addEventListener("change", edited);
    settingsState.notificationScope = {
      active: context.active, busy: context.setBusy,
      saved: () => context.setDirty(false),
      cleanup: () => { node.removeEventListener("input", edited); node.removeEventListener("change", edited); },
    };
    if (typeof loadAibotStatus === "function") await loadAibotStatus();
    if (!context.active()) return;
    if (typeof loadNotifyChannels === "function") await loadNotifyChannels({ active: context.active });
  } catch (_) {
    if (!context.active()) return;
    if (!host.contains(node)) {
      host.innerHTML = ""; host.appendChild(settingsDescription("通知渠道暂时无法加载，请刷新重试。"));
    }
    context.feedback("通知渠道暂时无法加载，请刷新重试。", true);
  }
}

async function settingsCloud(context) {
  context.root.innerHTML = "";
  context.root.appendChild(settingsDescription(
    "多账户独立管理；权限表为本地执行约束，不改云端授权；密钥不回显。"));
  const topBar = el("div", { class: "ram-toolbar" });
  const addButton = el("button", { class: "btn primary", type: "button", text: "添加账户" });
  topBar.appendChild(addButton);
  context.root.appendChild(topBar);
  const listWrap = el("div", { class: "form-col" });
  context.root.appendChild(listWrap);

  let assets = [];
  let conns = [];
  let openEditor = null;

  const closeEditor = () => { if (openEditor) { openEditor.close(); openEditor = null; } };

  const load = async () => {
    const [saved, assetsReply] = await Promise.all([
      api("/api/settings/global"),
      api("/api/assets").catch(() => null),
    ]);
    if (!context.active()) return false;
    if (!saved || !saved.ok) { context.feedback("配置加载失败，请重试。", true); return false; }
    assets = (assetsReply && assetsReply.ok && assetsReply.assets) || [];
    conns = (saved.ram_connections || []).map((c) => ({
      ...c,
      policies: (c.policies || []).map((p) => ({ name: p.name || "", text: p.text || "" })),
      assets: (c.assets || []).slice(),
      regions: (c.regions || []).slice(),
    }));
    renderList();
    return true;
  };

  const assetLabel = (id) => {
    const a = assets.find((x) => x.id === id);
    return a && a.display_name && a.display_name !== id ? `${id} · ${a.display_name}` : id;
  };

  const renderList = () => {
    closeEditor();
    listWrap.innerHTML = "";
    if (!conns.length) {
      listWrap.appendChild(settingsDescription("还没有云账户。"));
      return;
    }
    conns.forEach((entry, index) => {
      const row = el("div", { class: "ram-toolbar", style: "margin:0;padding:10px 0;border-bottom:1px solid var(--line-soft)" }, [
        el("strong", { text: entry.name || "(未命名账户)" }),
        el("span", {
          class: "muted small",
          text: `${entry.vendor === "aliyun" ? "阿里云" : entry.vendor} · ${entry.region || "自动地域"} · ${entry.enabled ? "启用" : "停用"} · 资产 ${entry.assets.length} · 权限表 ${entry.policies.length}`,
        }),
        el("div", { class: "spacer" }),
        el("button", { class: "btn", type: "button", text: "编辑", onclick: () => mountEditor(entry, index, row) }),
      ]);
      listWrap.appendChild(row);
    });
  };

  const toPayload = (entry) => ({
    id: entry.id || "",
    name: (entry.name || "").trim(),
    vendor: entry.vendor || "aliyun",
    enabled: entry.enabled !== false,
    region: (entry.region || "").trim(),
    regions: entry.regions || [],
    note: entry.note || "",
    policies: (entry.policies || []).map((p) => ({ name: (p.name || "").trim(), text: p.text || "" })),
    assets: entry.assets || [],
    access_key_id: entry._ak || "",
    access_key_secret: entry._sk || "",
  });

  const persist = async () => {
    const reply = await api("/api/settings/global", {
      method: "POST",
      body: JSON.stringify({ ram_connections: conns.map(toPayload) }),
    });
    if (reply && reply.ok) {
      conns = (reply.ram_connections || []).map((c) => ({
        ...c,
        policies: (c.policies || []).map((p) => ({ name: p.name || "", text: p.text || "" })),
        assets: (c.assets || []).slice(),
        regions: (c.regions || []).slice(),
      }));
      renderList();
      return true;
    }
    context.feedback((reply && (reply.message || reply.error)) || "保存失败，请重试。", true);
    return false;
  };

  // ── 可搜索多选下拉：已选以标签展示，不常驻资产列表 ──
  function makeAssetPicker(draft) {
    const wrap = el("div", { class: "ram-picker" });
    const control = el("div", { class: "ram-picker-control" });
    const panel = el("div", { class: "ram-picker-panel hidden" });
    const search = settingsInput("ram-ed-asset-search", "text", "", { placeholder: "搜索资产…" });
    const options = el("div", { class: "ram-picker-options" });

    const renderTags = () => {
      control.innerHTML = "";
      if (!draft.assets.length) control.appendChild(el("span", { class: "placeholder", text: "选择资产…" }));
      draft.assets.forEach((id) => {
        const tag = el("span", { class: "ram-tag" }, [el("span", { text: assetLabel(id) })]);
        tag.appendChild(el("button", {
          type: "button", text: "×",
          onclick: (event) => {
            if (event && event.stopPropagation) event.stopPropagation();
            draft.assets = draft.assets.filter((x) => x !== id);
            renderTags(); renderOptions(); context.setDirty(true);
          },
        }));
        control.appendChild(tag);
      });
    };
    const renderOptions = () => {
      options.innerHTML = "";
      const q = (search.value || "").trim().toLowerCase();
      assets.forEach((a) => {
        const label = assetLabel(a.id);
        if (q && !label.toLowerCase().includes(q)) return;
        const box = el("input", { type: "checkbox" });
        box.checked = draft.assets.includes(a.id);
        box.addEventListener("change", () => {
          if (box.checked) { if (!draft.assets.includes(a.id)) draft.assets.push(a.id); }
          else draft.assets = draft.assets.filter((x) => x !== a.id);
          renderTags(); context.setDirty(true);
        });
        options.appendChild(el("label", { text: label }, [box]));
      });
    };
    control.addEventListener("click", () => {
      panel.classList.toggle("hidden");
      if (!panel.classList.contains("hidden")) search.focus();
    });
    search.addEventListener("input", renderOptions);
    panel.appendChild(search);
    panel.appendChild(options);
    wrap.appendChild(control);
    wrap.appendChild(panel);
    renderTags();
    renderOptions();
    return wrap;
  }

  // ── 权限表 JSON 编辑窗口（独立弹窗） ──
  function openPolicyEditor(policy, isNew, draft, renderRows) {
    const name = settingsInput("ram-pol-name", "text", policy.name || "", { placeholder: "权限表名称" });
    const text = el("textarea", { rows: 12, placeholder: '{\n  "Version": "1",\n  "Statement": [ { "Effect": "Allow", "Action": ["swas-open:ListInstances"], "Resource": "*" } ]\n}' });
    text.value = policy.text || "";
    const status = el("p", { class: "muted small" });
    const validate = () => {
      try {
        const doc = JSON.parse(text.value.trim() || "{}");
        const stmts = Array.isArray(doc.Statement) ? doc.Statement : [doc.Statement];
        const actions = [];
        for (const stmt of stmts) {
          if (!stmt || String(stmt.Effect || "Allow").toLowerCase() === "deny") continue;
          const list = Array.isArray(stmt.Action) ? stmt.Action : [stmt.Action];
          for (const a of list) if (a) actions.push(String(a));
        }
        status.className = "small";
        status.textContent = text.value.trim() ? `校验通过，解析出 ${actions.length} 个动作。` : "空权限表。";
      } catch (err) {
        status.className = "error";
        status.textContent = "JSON 校验失败：" + err.message;
      }
    };
    showModal(isNew ? "添加权限表" : "编辑权限表", [
      settingsField("名称", name),
      settingsField("RAM JSON", text),
      el("div", { class: "ram-toolbar" }, [
        el("button", { class: "btn", type: "button", text: "校验", onclick: validate }),
        el("button", {
          class: "btn", type: "button", text: "格式化",
          onclick: () => {
            try {
              text.value = JSON.stringify(JSON.parse(text.value.trim()), null, 2);
              validate();
            } catch (err) {
              status.className = "error";
              status.textContent = "JSON 校验失败：" + err.message;
            }
          },
        }),
      ]),
      status,
    ]);
    const footer = $("modal") && $("modal").querySelector(".modal-card > .modal-actions");
    const delBtn = el("button", { class: "btn", type: "button", text: "删除" });
    if (isNew) delBtn.classList.add("hidden");
    else delBtn.addEventListener("click", () => {
      draft.policies = draft.policies.filter((p) => p !== policy);
      if (!draft.policies.length) draft.policies.push({ name: "权限表 1", text: "" });
      context.setDirty(true);
      renderRows();
      closeModal();
    });
    const cancelBtn = el("button", { class: "btn", type: "button", text: "取消", onclick: () => closeModal() });
    const saveBtn = el("button", {
      class: "btn primary", type: "button", text: "保存",
      onclick: () => {
        policy.name = name.value.trim() || policy.name;
        policy.text = text.value;
        if (isNew) draft.policies.push(policy);
        context.setDirty(true);
        renderRows();
        closeModal();
      },
    });
    if (footer) [delBtn, cancelBtn, saveBtn].forEach((b) => footer.appendChild(b));
  }

  function mountEditor(entry, index, anchorRow) {
    closeEditor();
    const isNew = index == null;
    const draft = isNew
      ? { name: "", vendor: "aliyun", enabled: true, region: "", regions: [], note: "", policies: [], assets: [], access_key_set: false, _ak: "", _sk: "" }
      : { ...entry, policies: entry.policies.map((p) => ({ ...p })), assets: entry.assets.slice(), regions: entry.regions.slice(), _ak: "", _sk: "" };

    const editor = el("div", { class: "ram-editor" });
    editor.appendChild(el("h3", { text: isNew ? "添加账户" : `编辑账户 · ${draft.name || "(未命名)"}` }));

    // 基本信息：单列依次排列
    const basic = el("div", { class: "settings-card" });
    basic.appendChild(el("h3", { text: "基本信息" }));
    const name = settingsInput("ram-ed-name", "text", draft.name || "", { placeholder: "如 主账号-香港" });
    basic.appendChild(settingsField("账户名称", name));
    const vendor = el("select", { id: "ram-ed-vendor" });
    [["aliyun", "阿里云"]].forEach(([value, label]) => {
      const opt = el("option", { value, text: label });
      if ((draft.vendor || "aliyun") === value) opt.selected = true;
      vendor.appendChild(opt);
    });
    basic.appendChild(settingsField("云厂商", vendor));
    const enabled = el("input", { id: "ram-ed-enabled", type: "checkbox" });
    enabled.checked = draft.enabled !== false;
    basic.appendChild(settingsField("启停状态", enabled));
    const keyId = settingsInput("ram-ed-ak", "text", "", {
      placeholder: draft.access_key_set ? "已保存；留空保留" : "AccessKey ID",
    });
    basic.appendChild(settingsField("AccessKey ID", keyId));
    const keySecret = settingsInput("ram-ed-sk", "password", "", {
      autocomplete: "new-password",
      placeholder: draft.access_key_set ? "已保存；留空保留" : "AccessKey Secret",
    });
    basic.appendChild(settingsField("AccessKey Secret", keySecret));
    const region = settingsInput("ram-ed-region", "text", draft.region || "", {
      placeholder: "留空 = 自动发现", list: "ram-ed-region-options",
    });
    const regionOptions = el("datalist", { id: "ram-ed-region-options" });
    (draft.regions || []).forEach((r) => regionOptions.appendChild(el("option", { value: r })));
    basic.appendChild(settingsField("地域", region));
    basic.appendChild(regionOptions);
    const note = settingsInput("ram-ed-note", "text", draft.note || "", { placeholder: "备注（仅本地展示）" });
    basic.appendChild(settingsField("备注", note));
    editor.appendChild(basic);

    // 资产绑定：可搜索多选下拉 + 标签
    const assetCard = el("div", { class: "settings-card" });
    assetCard.appendChild(el("h3", { text: "资产绑定" }));
    const picker = makeAssetPicker(draft);
    assetCard.appendChild(picker);
    editor.appendChild(assetCard);

    // 权限表：默认仅名称列表，JSON 编辑进独立弹窗
    const policyCard = el("div", { class: "settings-card" });
    policyCard.appendChild(el("h3", { text: "权限表" }));
    const policyList = el("div");
    const renderRows = () => {
      policyList.innerHTML = "";
      if (!draft.policies.length) {
        policyList.appendChild(el("div", { class: "ram-policy-row muted small", text: "暂无权限表。" }));
      }
      draft.policies.forEach((policy, pIndex) => {
        policyList.appendChild(el("div", { class: "ram-policy-row" }, [
          el("span", { text: policy.name || `权限表 ${pIndex + 1}` }),
          el("div", { class: "spacer", style: "flex:1" }),
          el("button", { class: "btn", type: "button", text: "编辑", onclick: () => openPolicyEditor(policy, false, draft, renderRows) }),
        ]));
      });
    };
    renderRows();
    policyCard.appendChild(policyList);
    policyCard.appendChild(el("button", {
      class: "btn", type: "button", text: "添加权限表",
      onclick: () => openPolicyEditor({ name: `权限表 ${draft.policies.length + 1}`, text: "" }, true, draft, renderRows),
    }));
    editor.appendChild(policyCard);

    // 操作条
    const testResult = el("p", { class: "muted small", style: "flex:1 1 220px" });
    const testBtn = el("button", {
      class: "btn", type: "button", text: "连接测试",
      onclick: async () => {
        testBtn.disabled = true;
        testResult.className = "muted small";
        testResult.textContent = "测试中…";
        try {
          const reply = await api("/api/settings/ram/test", {
            method: "POST",
            body: JSON.stringify({
              entry: {
                id: draft.id || "",
                name: draft.name || "测试",
                vendor: vendor.value,
                region: region.value.trim(),
                note: note.value,
                enabled: true,
                policies: draft.policies.map((p) => ({ name: p.name, text: p.text })),
                assets: draft.assets,
                access_key_id: keyId.value.trim(),
                access_key_secret: keySecret.value.trim(),
              },
            }),
          });
          if (!reply || !reply.ok) {
            testResult.className = "error";
            testResult.textContent = (reply && (reply.message || reply.error)) || "连接测试失败。";
            return;
          }
          const t = reply.test || {};
          const caps = t.capabilities || {};
          testResult.className = "small";
          testResult.textContent = `凭据 ✓ · ${(t.regions || []).length ? "地域 " + t.regions.join("、") : "无地域"} · 允许 ${(caps.allowed || []).length} / 拒绝 ${(caps.denied || []).length}`;
          if (!region.value.trim() && t.region_used) {
            region.value = t.region_used;
            (t.regions || []).forEach((r) => {
              if (!regionOptions.querySelector(`option[value="${r}"]`)) regionOptions.appendChild(el("option", { value: r }));
            });
            draft.regions = t.regions || [];
          }
        } catch (_) {
          testResult.className = "error";
          testResult.textContent = "请求未完成，请重试。";
        } finally {
          testBtn.disabled = false;
        }
      },
    });

    const delBtn = el("button", { class: "btn", type: "button", text: isNew ? "" : "删除此账户" });
    if (!isNew) {
      let armed = false;
      delBtn.addEventListener("click", async () => {
        if (!armed) { armed = true; delBtn.textContent = "确认删除？再点一次"; return; }
        conns.splice(index, 1);
        await persist();
      });
    } else {
      delBtn.classList.add("hidden");
    }
    const cancelBtn = el("button", { class: "btn", type: "button", text: "取消", onclick: () => { closeEditor(); renderList(); } });
    const saveBtn = el("button", {
      class: "btn primary", type: "button", text: "保存",
      onclick: async () => {
        saveBtn.disabled = true;
        try {
          draft.name = name.value;
          draft.vendor = vendor.value;
          draft.enabled = enabled.checked;
          draft.region = region.value.trim();
          draft.note = note.value;
          draft._ak = keyId.value.trim();
          draft._sk = keySecret.value.trim();
          if (isNew) conns.push(draft);
          else conns[index] = draft;
          if (await persist()) context.setDirty(false);
          else if (isNew) conns.pop();
        } finally {
          saveBtn.disabled = false;
        }
      },
    });
    editor.appendChild(el("div", { class: "ram-toolbar" }, [
      testBtn, testResult,
      el("div", { class: "spacer" }),
      delBtn, cancelBtn, saveBtn,
    ]));

    if (isNew) listWrap.insertBefore(editor, listWrap.firstChild);
    else if (anchorRow && anchorRow.parentElement) {
      anchorRow.parentElement.insertBefore(editor, anchorRow.nextSibling);
    } else {
      listWrap.appendChild(editor);
    }
    openEditor = { close: () => editor.remove() };
  }

  addButton.addEventListener("click", () => {
    if (openEditor) { closeEditor(); renderList(); }
    mountEditor(null, null, null);
  });
  await load();
}

async function settingsAbout(context) {
  const reply = await api("/api/settings/about"); if (!context.active()) return;
  if (!reply?.ok) throw new Error("about_unavailable");
  context.root.innerHTML = "";
  const card = settingsCard("Ayana", "事件驱动的运维工作台" );
  [["Ayana 版本", reply.ayana_version], ...(reply.agent_mode === "lite" ? [["Agent 模式", "轻量后台值班"]] : [["MiMoCode 版本", reply.mimocode_version || "未检测到"]])].forEach(([label, value]) => card.appendChild(el("div", { class: "settings-row" }, [el("span", { text: label }), el("strong", { text: value || "未知" })])));
  const project = reply.project_url === "https://github.com/wwqjss/Ayana" ? reply.project_url : "https://github.com/wwqjss/Ayana";
  card.appendChild(el("div", { class: "settings-row" }, [el("span", { text: "项目地址" }), el("a", { href: project, target: "_blank", rel: "noopener noreferrer", text: "GitHub · Ayana ↗" })]));
  const status = el("p", { id: "settings-update-result", class: "settings-description", "aria-live": "polite", text: "检查更新会查询项目发布版本。" }); card.appendChild(status);
  context.root.appendChild(card);
  if (state.user?.is_admin) context.button("检查更新", async () => {
    context.setBusy(true); status.textContent = "正在检查更新…";
    try {
      const checked = await api("/api/settings/updates/check", { method: "POST", body: "{}" }); if (!context.active()) return;
      status.textContent = checked?.message || (checked?.ok ? checked.update_available ? "发现新版本。" : "检查完成。" : "暂时无法检查更新，请稍后重试。");
      const release = checked?.release_url || checked?.url;
      if (checked?.ok && typeof release === "string" && release.startsWith("https://github.com/wwqjss/Ayana/releases/")) card.appendChild(el("a", { href: release, target: "_blank", rel: "noopener noreferrer", text: "查看更新说明 ↗" }));
    } finally { context.setBusy(false); }
  });

}

function settingsNotificationSaving(value) {
  const scope = settingsState.notificationScope;
  if (!scope || !scope.active()) return true;
  if (value && settingsState.busy) return false;
  scope.busy(value); return true;
}
function settingsNotificationSaved() {
  const scope = settingsState.notificationScope;
  if (scope && scope.active()) scope.saved();
}
