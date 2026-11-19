/* Ayana Web 控制台 */
const state = {
  csrf: "",
  user: null,
  agentMode: "mimo",
  tab: "overview",
  monitorSub: "metrics",
  notifySub: "messages",
  connectionsSub: "hosts",
  incidentsSub: "list",
  assets: [],
  knowledge: [],
};

function $(id) { return document.getElementById(id); }
function on(id, ev, fn) {
  const n = $(id);
  if (n) n.addEventListener(ev, fn);
  return n;
}
/** 视觉省略：超长文本加 …，完整内容放 title / 展开层（不丢数据） */
function ellipsize(s, n) {
  s = String(s ?? "");
  return s.length > n ? s.slice(0, n) + "…" : s;
}
/** 统一空态：图标 + 标题 + 引导语（可选操作） */
function emptyState(title, hint, action) {
  const card = el("div", { class: "empty-state card" }, [
    el("div", { class: "empty-icon", "aria-hidden": "true", text: "◎" }),
    el("div", { class: "empty-title", text: title }),
  ]);
  if (hint) card.appendChild(el("div", { class: "empty-hint", text: hint }));
  if (action) card.appendChild(action);
  return card;
}

/** 极简 Markdown 渲染（标题/列表/粗体/行内代码/代码块/段落），带标题 id 供 TOC 锚点 */
function renderMarkdown(md) {
  const box = el("div", { class: "md-body" });
  const lines = (md || "").split(/\r?\n/);
  let ul = null;
  let pre = null;
  const flushUl = () => { ul = null; };
  const flushPre = () => { pre = null; };
  lines.forEach((line) => {
    if (pre !== null) {
      if (line.trim().startsWith("```")) { flushPre(); return; }
      pre.textContent += (pre.textContent ? "\n" : "") + line;
      return;
    }
    const t = line.trim();
    if (t.startsWith("```")) {
      flushUl();
      pre = el("pre", {});
      pre.appendChild(el("code", { text: "" }));
      // keep code text in pre
      box.appendChild(pre);
      return;
    }
    if (!t) { flushUl(); return; }
    const hm = t.match(/^(#{1,4})\s+(.*)$/);
    if (hm) {
      flushUl();
      const level = hm[1].length;
      const text = hm[2].replace(/`([^`]+)`/g, "$1");
      const id = "h-" + text.replace(/[^\w一-龥]+/g, "-").replace(/^-|-$/g, "").slice(0, 40);
      const tag = level === 1 ? "h2" : level === 2 ? "h3" : level === 3 ? "h4" : "div";
      const node = el(tag, {
        text,
        id,
        style:
          level === 1
            ? "font-size:18px;margin:18px 0 10px"
            : level === 2
              ? "font-size:15px;margin:16px 0 8px"
              : "font-size:13px;font-weight:600;margin:12px 0 6px",
      });
      node.dataset.level = String(level);
      box.appendChild(node);
      return;
    }
    const m = t.match(/^[-*]\s+(.*)$/);
    if (m) {
      if (!ul) {
        ul = el("ul", { style: "margin:6px 0 10px 20px;color:var(--dim);font-size:13px;line-height:1.55" });
        box.appendChild(ul);
      }
      ul.appendChild(el("li", { text: m[1].replace(/`([^`]+)`/g, "$1").replace(/\*\*([^*]+)\*\*/g, "$1") }));
      return;
    }
    if (/^\d+\.\s+/.test(t)) {
      if (!ul) {
        ul = el("ol", { style: "margin:6px 0 10px 20px;color:var(--dim);font-size:13px;line-height:1.55" });
        box.appendChild(ul);
      }
      ul.appendChild(el("li", { text: t.replace(/^\d+\.\s+/, "").replace(/`([^`]+)`/g, "$1") }));
      return;
    }
    flushUl();
    // 箭头/关系行保持 monospace 观感
    if (t.includes("→") || t.startsWith("- ")) {
      box.appendChild(el("p", {
        text: t.replace(/`([^`]+)`/g, "$1"),
        class: "muted",
        style: "font-size:13px;line-height:1.6;margin:3px 0;font-family:ui-monospace,SFMono-Regular,Menlo,monospace",
      }));
      return;
    }
    box.appendChild(el("p", {
      text: t.replace(/`([^`]+)`/g, "$1").replace(/\*\*([^*]+)\*\*/g, "$1"),
      class: "",
      style: "font-size:13.5px;line-height:1.7;margin:8px 0;color:var(--ink)",
    }));
  });
  return box;
}

function collectToc(md) {
  const toc = [];
  (md || "").split(/\r?\n/).forEach((line) => {
    const m = line.trim().match(/^(#{1,4})\s+(.*)$/);
    if (!m) return;
    const level = m[1].length;
    const text = m[2].replace(/`([^`]+)`/g, "$1");
    const id = "h-" + text.replace(/[^\w一-龥]+/g, "-").replace(/^-|-$/g, "").slice(0, 40);
    if (level >= 1 && level <= 3) toc.push({ level, text, id });
  });
  return toc;
}
function el(tag, attrs = {}, children = []) {
  const n = document.createElement(tag);
  Object.entries(attrs).forEach(([k, v]) => {
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (k.startsWith("on") && typeof v === "function") n.addEventListener(k.slice(2), v);
    else if (["disabled", "checked", "selected", "multiple", "required", "hidden"].includes(k)) { if (v) n.setAttribute(k, ""); }
    else if (v !== undefined && v !== null) n.setAttribute(k, v);
  });
  (children || []).forEach((c) => n.appendChild(typeof c === "string" ? document.createTextNode(c) : c));
  return n;
}

async function api(path, opts = {}) {
  const headers = { "Content-Type": "application/json" };
  if (state.csrf) headers["X-CSRF-Token"] = state.csrf;
  const res = await fetch(path, {
    credentials: "same-origin",
    headers,
    ...opts,
  });
  let data = null;
  try { data = await res.json(); } catch (_) { data = { ok: false, error: "bad_response" }; }
  // 首登强制改密：任何受保护 API 被拒时，切到正式改密页，不得留在业务界面
  if (data && data.error === "password_change_required") {
    showPasswordChange(true);
  }
  return data;
}

/* ---- i18n maps ---- */
const ZH_CAP = {
  "service.restart": "重启服务",
  "service.start": "启动服务",
  "service.stop": "停止服务",
  "container.restart": "重启容器",
  "asset.summary": "资产摘要",
  "service.status": "服务状态",
  "service.logs": "服务日志",
  "port.listen": "端口监听",
  "disk.usage": "磁盘使用",
  "memory.available": "内存可用",
  "load.current": "负载",
  "probe.status": "探测状态",
};

const ZH = {
  // status
  open: "处理中",
  resolved: "已恢复",
  closed: "已关闭",
  // stage
  pending: "待调查",
  investigating: "调查中",
  awaiting_approval: "待批准",
  executing: "执行中",
  verifying: "验证中",
  watching: "观察中",
  done: "完成",
  need_human: "需人工",
  // action state
  proposed: "已提案",
  approved: "已批准",
  dispatched: "已派发",
  success: "成功",
  failure: "失败",
  unknown: "结果未知",
  cancelled: "已取消",
  expired: "已过期",
  // alert names
  TargetDown: "探测目标不可达",
  PrometheusJobMissing: "采集目标丢失",
  PrometheusNotConnectedToAlertmanager: "Prometheus 未连接告警",
  DiskUsageHigh: "磁盘使用率过高",
  MemoryLow: "可用内存不足",
  // need_human 原因码
  recovery_evidence_timeout: "恢复证据缺失超时",
  manual_review: "人工复核",
};

function zh(s) {
  return ZH[s] || s;
}

function fmtTime(ts) {
  if (!ts) return "-";
  const d = new Date(ts * 1000);
  return d.toLocaleString("zh-CN", { hour12: false });
}

function badge(text, cls) {
  return el("span", { class: "badge " + (cls || "dim"), text });
}

/* ---- login（两阶段） ---- */
function showLogin() {
  if (typeof window.suspendAgentWorkbench === "function") window.suspendAgentWorkbench();
  if (typeof closeSettings === "function") closeSettings(true);
  if (typeof closeAccountMenu === "function") closeAccountMenu();
  $("login-view").classList.remove("hidden");
  $("main-view").classList.add("hidden");
  const pvc = $("pw-change-view");
  if (pvc) pvc.classList.add("hidden");
  const sv = $("setup-view");
  if (sv) sv.classList.add("hidden");
  const s1 = $("login-step1"), s2 = $("login-step2");
  if (s1) s1.classList.remove("hidden");
  if (s2) s2.classList.add("hidden");
  const err = $("login-error");
  if (err) err.textContent = "";
  resetRecoveryToggle();
}

function showMain() {
  $("login-view").classList.add("hidden");
  const pvc = $("pw-change-view");
  if (pvc) pvc.classList.add("hidden");
  const sv = $("setup-view");
  if (sv) sv.classList.add("hidden");
  $("main-view").classList.remove("hidden");
  $("username").textContent = state.user && state.user.username || "";
  $("ver").textContent = state.version || "";
  const { tab, focus } = currentTabFromHash();
  activateTab(tab, focus);
}

function resetRecoveryToggle() {
  const rec = $("recovery-field");
  const totpField = $("totp-field");
  const totp = $("login-totp");
  const link = $("use-recovery");
  if (rec) rec.classList.add("hidden");
  if (totpField) totpField.classList.remove("hidden");
  if (totp) {
    totp.value = "";
    totp.placeholder = "6 位动态码";
    totp.classList.remove("hidden");
  }
  if (link) link.textContent = "使用恢复码";
}

/* ---- 正式改密页（首登强制 / 普通主动） ---- */
function showPasswordChange(forced) {
  const pvc = $("pw-change-view");
  if (!pvc) return;
  $("login-view").classList.add("hidden");
  $("main-view").classList.add("hidden");
  const sv = $("setup-view");
  if (sv) sv.classList.add("hidden");
  pvc.classList.remove("hidden");
  state.pwChangeForced = !!forced;
  const desc = $("pw-change-desc");
  const oldWrap = $("pw-old-wrap");
  const cancelBtn = $("pw-change-cancel");
  const err = $("pw-change-error");
  if (err) err.textContent = "";
  if (forced) {
    if (desc) desc.textContent = "首次登录或口令已重置，请设置新密码后继续。完成前无法使用控制台功能。";
    if (oldWrap) oldWrap.classList.add("hidden");
    if (cancelBtn) cancelBtn.classList.add("hidden");
    const oldInput = $("pw-old");
    if (oldInput) oldInput.value = "";
  } else {
    if (desc) desc.textContent = "修改登录密码。需要验证当前密码；成功后需重新登录。";
    if (oldWrap) oldWrap.classList.remove("hidden");
    if (cancelBtn) cancelBtn.classList.remove("hidden");
  }
  const n = $("pw-new"), c = $("pw-confirm");
  if (n) { n.value = ""; n.focus(); }
  if (c) c.value = "";
}

/* ---- 一次性 Token 注册管理员 ---- */
function showSetupRegister(tokenHint) {
  const sv = $("setup-view");
  if (!sv) return;
  $("login-view").classList.add("hidden");
  $("main-view").classList.add("hidden");
  const pvc = $("pw-change-view");
  if (pvc) pvc.classList.add("hidden");
  sv.classList.remove("hidden");
  const hint = $("setup-token-hint");
  if (hint && tokenHint) {
    hint.textContent = "Token 文件：" + tokenHint + "（权限 600，用完即失效）。";
  }
  const err = $("setup-error");
  if (err) err.textContent = "";
  const t = $("setup-token");
  if (t) t.focus();
}

on("setup-form", "submit", async (e) => {
  e.preventDefault();
  const err = $("setup-error");
  if (err) err.textContent = "";
  const token = (($("setup-token") || {}).value || "").trim();
  const username = (($("setup-username") || {}).value || "").trim();
  const password = (($("setup-password") || {}).value || "");
  const confirm = (($("setup-confirm") || {}).value || "");
  if (!token) { if (err) err.textContent = "请输入初始化 Token"; return; }
  if (!username || username.length < 2) { if (err) err.textContent = "请输入用户名（至少 2 位）"; return; }
  if (password.length < 10) {
    if (err) err.textContent = `密码至少 10 位（当前 ${password.length} 位）`;
    return;
  }
  if (password !== confirm) { if (err) err.textContent = "两次输入的密码不一致"; return; }
  const res = await api("/api/setup/register", {
    method: "POST",
    body: JSON.stringify({ token, username, password, confirm_password: confirm }),
  });
  if (!res || !res.ok) {
    if (err) err.textContent = (res && (res.message || res.error)) || "注册失败";
    return;
  }
  state.csrf = res.csrf_token || "";
  state.user = res.user || { username, is_admin: true, must_change_password: false };
  state.agentMode = res.agent_mode || "mimo";
  showMain();
  await loadMeta();
});

on("use-recovery", "click", (e) => {
  e.preventDefault();
  const rec = $("recovery-field");
  const totpField = $("totp-field");
  const link = $("use-recovery");
  if (!rec || !totpField) return;
  const useRec = rec.classList.contains("hidden");
  if (useRec) {
    rec.classList.remove("hidden");
    totpField.classList.add("hidden");
    if (link) link.textContent = "改用动态码";
    const r = $("login-recovery");
    if (r) r.focus();
  } else {
    resetRecoveryToggle();
  }
});

on("pw-change-cancel", "click", () => {
  // 仅普通主动改密可取消；首登强制改密不允许进入业务界面
  if (state.pwChangeForced) return;
  showMain();
});

on("pw-change-logout", "click", async () => {
  try { await api("/api/logout", { method: "POST", body: "{}" }); } catch (_) {}
  state.csrf = "";
  state.user = null;
  state.pendingLogin = null;
  state.pwChangeForced = false;
  showLogin();
});

on("pw-change-form", "submit", async (e) => {
  e.preventDefault();
  const err = $("pw-change-error");
  const forced = !!state.pwChangeForced;
  const oldPw = (($("pw-old") || {}).value || "");
  const newPw = (($("pw-new") || {}).value || "");
  const confirmPw = (($("pw-confirm") || {}).value || "");
  if (err) err.textContent = "";
  if (!newPw) { if (err) err.textContent = "请输入新密码"; return; }
  if (newPw.length < 10) {
    if (err) err.textContent = `新密码至少 10 位（当前 ${newPw.length} 位）`;
    return;
  }
  if (newPw !== confirmPw) {
    if (err) err.textContent = "两次输入的新密码不一致";
    return;
  }
  if (!forced && !oldPw) {
    if (err) err.textContent = "请输入当前密码";
    return;
  }
  if (forced && oldPw && oldPw === newPw) {
    if (err) err.textContent = "新密码不能与当前密码相同";
    return;
  }
  const body = { new_password: newPw, confirm_password: confirmPw };
  if (!forced) body.old_password = oldPw;
  const res = await api("/api/password", {
    method: "POST",
    body: JSON.stringify(body),
  });
  if (!res || !res.ok) {
    if (err) err.textContent = (res && (res.message || res.error)) || "修改密码失败";
    return;
  }
  if (forced) {
    // 首登/重置改密成功：会话保留，直接进入控制台（监控在资源页配置）
    if (state.user) state.user.must_change_password = false;
    state.pwChangeForced = false;
    showMain();
    await loadMeta();
    return;
  }
  // 普通主动改密：会话已撤销，回登录页
  state.csrf = "";
  state.user = null;
  showLogin();
  const le = $("login-error");
  if (le) le.textContent = "密码已修改，请使用新密码登录。";
});

on("chg-pw-btn", "click", () => openSettings("profile"));

/* ---- MiMoCode model and runtime management ---- */
/* ---- 运维软约束 / MiMoCode 管理（最终架构） ---- */
async function openOpsConstraints() { return openSettings("prompts"); }

async function openLiteAgentSettings(host = null, context = null) {
  const active = () => !context || context.active();
  const wrap = el("div", { class: "settings-card form-col" });
  const present = () => {
    if (!active()) return;
    if (host) host.replaceChildren(wrap); else showModal("轻量后台值班", [wrap]);
  };
  wrap.appendChild(el("h3", { text: "轻量后台值班 Agent" }));
  wrap.appendChild(el("p", { class: "muted small", text: "自动处理告警、调查、修复并核对恢复。此模式不需要 MiMoCode，不提供聊天、交互终端或人工接管。" }));
  present();
  let saved;
  try { saved = await api("/api/settings/global"); }
  catch (_) { if (active()) wrap.appendChild(el("p", { class: "error", text: "配置加载失败，请重试。" })); return; }
  if (!active()) return;
  if (!saved || !saved.ok) { wrap.appendChild(el("p", { class: "error", text: saved && saved.message || "配置暂不可用。" })); return; }
  const base = el("input", { id: "lite-base-url", type: "url", value: saved.llm_base_url || "", placeholder: "https://api.example.com/v1" });
  const model = el("input", { id: "lite-model", value: saved.llm_model || "", placeholder: "支持工具调用的模型 ID" });
  const key = el("input", { id: "lite-api-key", type: "password", autocomplete: "new-password", placeholder: saved.llm_api_key_set ? "已保存；留空保留，更换地址需重新填写" : "填写 API Key" });
  const message = el("p", { class: "muted small", role: "status" });
  [["接口地址", base], ["模型 ID", model], ["API Key", key]].forEach(([label, input]) => {
    wrap.appendChild(el("label", { text: label }, [input]));
    input.addEventListener("input", () => { if (context) context.setDirty(true); });
  });
  wrap.appendChild(el("p", { class: "muted small", text: "使用兼容 OpenAI Chat Completions 且支持工具调用的 HTTPS 接口。密钥不会回填。保存后在下一次后台任务读取；测试会发起一次真实模型请求。" }));
  let busy = false;
  const buttons = [];
  const run = async (test) => {
    if (busy || !active()) return;
    if (!base.value.trim() || !model.value.trim()) { message.textContent = "请填写接口地址和模型 ID。"; message.className = "error"; return; }
    busy = true; if (context) context.setBusy(true);
    [...buttons, base, model, key].forEach((node) => { node.disabled = true; });
    message.className = "muted small"; message.textContent = test ? "正在验证模型连接…" : "正在保存…";
    try {
      const reply = await api(test ? "/api/settings/model/test" : "/api/settings/global", { method: "POST", body: JSON.stringify({ llm_base_url: base.value.trim(), llm_model: model.value.trim(), llm_api_key: key.value.trim() }) });
      if (!active()) return;
      message.className = reply && reply.ok ? "small" : "error";
      message.textContent = reply && reply.ok ? test ? "连接成功，配置尚未保存。" : "已保存，下次后台任务读取配置。" : reply && (reply.message || reply.error) || "操作未完成，请重试。";
      if (reply && reply.ok && !test) { key.value = ""; key.placeholder = "已保存；留空保留，更换地址需重新填写"; if (context) context.setDirty(false); }
    } catch (_) { if (active()) { message.className = "error"; message.textContent = "请求未完成，请刷新核对后重试。"; } }
    finally { busy = false; if (context) context.setBusy(false); [...buttons, base, model, key].forEach((node) => { node.disabled = false; }); }
  };
  [["测试连接", true], ["保存模型配置", false]].forEach(([text, test]) => {
    const button = el("button", { class: test ? "btn" : "btn primary", type: "button", text, onclick: () => run(test) });
    buttons.push(button);
    if (context && !test) context.actions.appendChild(button); else wrap.appendChild(button);
  });
  wrap.appendChild(message);
}

async function openMimoAdmin(host = null, context = null) {
  if (state.agentMode === "lite") return openLiteAgentSettings(host, context);
  const current = () => !context || context.active();
  const present = (title, children) => {
    if (!current()) return;
    if (host) { host.innerHTML = ""; children.forEach((child) => host.appendChild(child)); }
    else showModal(title, children);
  };
  const generation = (openMimoAdmin.generation || 0) + 1;
  openMimoAdmin.generation = generation;
  let initialStatus, initialConfig;
  try {
    [initialStatus, initialConfig] = await Promise.all([api("/api/mimo/status"), api("/api/mimo/provider")]);
  } catch (_) {
    if (openMimoAdmin.generation === generation) present("MiMoCode 管理", [el("p", { class: "error", text: "配置加载未完成，请重试。" })]);
    return;
  }
  if (openMimoAdmin.generation !== generation || !current()) return;
  if (!initialConfig || !initialConfig.ok) {
    present("MiMoCode 管理", [el("p", { class: "error", text: (initialConfig && initialConfig.message) || "配置暂时不可用或无管理权限。" })]);
    return;
  }
  const wrap = el("div", { class: host ? "settings-card form-col" : "form-col" });
  wrap.appendChild(el("h3", { text: host ? "MiMoCode" : "MiMoCode 管理" }));
  const cli = initialStatus || {};
  wrap.appendChild(el("p", { class: "muted small", text: host ? `MiMoCode ${cli.exists ? "已安装 · " + (cli.version || "") : "暂不可用"} · 会话按需启动` : `CLI：${cli.exists ? "已安装 " + (cli.version || "") : "未安装或状态不可用"} · unit：${(cli.unit && cli.unit.detail) || "未配置"}` }));
  const statusLine = el("p", { class: "error" });
  wrap.appendChild(statusLine);
  let config = initialConfig;
  let selectedProvider = "";
  let keyStatusLabel = null;
  const active = () => current() && openMimoAdmin.generation === generation && (host ? host.contains(wrap) : $("modal-body").children[0] === wrap && !$("modal").classList.contains("hidden"));
  const updateStatus = (reply) => {
    config = reply;
    const ver = config.verification || {};
    const prefix = (config.model || "").split("/")[0];
    selectedProvider = ver.provider_id || config.provider_id || prefix || "";
    if (keyStatusLabel) {
      const provider = (config.providers || []).find((item) => item.name === selectedProvider) || {};
      keyStatusLabel.textContent = provider.key_set ? "API Key（已保存，留空保留；更换地址需重新填写）" : "API Key";
    }
    statusLine.className = host ? (config.available ? "settings-status ok" : "settings-status warn") : config.available ? "small" : "error";
    statusLine.textContent = config.available
      ? `已保存配置：MiMoCode 可用 · 模型 ${ver.model || config.model || "?"} · 验证通过`
      : `已保存配置尚未通过连接验证（${ver.last_result || "未测试"}）。请测试连接并保存配置。`;
  };
  updateStatus(config);
  const refreshStatus = async () => {
    try {
      const reply = await api("/api/mimo/provider");
      if (!active()) return;
      if (reply && reply.ok) updateStatus(reply);
      else { statusLine.className = "error"; statusLine.textContent = "保存状态暂时无法确认，请刷新后重试。"; }
    } catch (_) {
      if (active()) { statusLine.className = "error"; statusLine.textContent = "保存状态暂时无法确认，请刷新后重试。"; }
    }
  };
  if (state.user && state.user.is_admin) {
    const verification = config.verification || {};
    const selected = (config.providers || []).find((provider) => provider.name === selectedProvider) || {};
    const baseInput = el("input", { id: "mimo-base-url", type: "url", placeholder: "https://api.xiaomimimo.com/v1", value: verification.base_url || selected.baseURL || "" });
    const modelInput = el("input", { id: "mimo-model", placeholder: "例如 mimo-v2.6-pro", value: verification.model || (config.model || "").split("/").slice(1).join("/") || "" });
    const keyInput = el("input", { id: "mimo-api-key", type: "password", autocomplete: "new-password", placeholder: "粘贴你的 API Key" });
    keyStatusLabel = el("span", { text: selected.key_set ? "API Key（已保存，留空保留；更换地址需重新填写）" : "API Key" });
    const keyLabel = el("label", {}, [keyStatusLabel, keyInput]);
    wrap.appendChild(el("h4", { text: "模型与 API（由你填写）" }));
    wrap.appendChild(el("label", { text: "Base URL" }, [baseInput]));
    wrap.appendChild(el("label", { text: "模型 ID" }, [modelInput]));
    wrap.appendChild(keyLabel);
    const message = el("p", { class: "error" });
    let busy = false, revision = 0;
    const controls = [];
    const fields = () => ({ provider_id: selectedProvider, base_url: baseInput.value.trim(), model: modelInput.value.trim(), api_key: keyInput.value.trim() });
    [baseInput, modelInput, keyInput].forEach((input) => input.addEventListener("input", () => {
      revision += 1;
      if (context) context.setDirty(true);
      message.className = "muted small";
      message.textContent = "当前输入已修改，之前的测试结果不适用；请重新测试或保存并验证。";
    }));
    const run = async (kind) => {
      if (busy || !active()) return;
      if (kind === "clear" && !confirm("清除当前 Provider 已保存的 API Key？清除后需重新配置并验证。")) return;
      const submitted = fields(), submittedRevision = revision;
      busy = true;
      if (context) context.setBusy(true);
      controls.forEach((button) => { button.disabled = true; });
      message.className = "muted small";
      message.textContent = kind === "test" ? "正在真实调用模型…" : kind === "save" ? "保存前验证中…" : "正在清除密钥…";
      try {
        const path = kind === "test" ? "/api/mimo/provider/test" : kind === "save" ? "/api/mimo/provider" : "/api/mimo/provider/clear";
        const body = kind === "clear" ? { provider_id: submitted.provider_id } : { ...submitted, ...(kind === "save" ? { test: true } : {}) };
        const reply = await api(path, { method: "POST", body: JSON.stringify(body) });
        if (!active()) return;
        await refreshStatus();
        if (!active()) return;
        if (revision !== submittedRevision) {
          message.className = "muted small";
          message.textContent = "当前输入已变化，请重新验证当前内容；已保存状态见上方。";
          return;
        }
        if (kind === "test") {
          message.className = reply && reply.ok ? "small" : "error";
          message.textContent = reply && reply.ok
            ? "当前输入连接成功。未保存的修改仍需点击「保存并验证」。"
            : (reply && (reply.message || reply.error)) || "测试未通过，请检查配置。";
        } else if (reply && reply.ok) {
          keyInput.value = "";
          if (context && kind === "save") context.setDirty(false);
          message.className = kind === "save" && !reply.verified ? "error" : "small";
          message.textContent = kind === "clear" ? "已清除密钥，验证状态已重置。" : reply.verified ? "配置已保存，连接验证通过。" : "配置已保存但尚未验证，当前不可用。";
        } else {
          message.className = "error";
          message.textContent = (reply && (reply.message || reply.error)) || "操作未完成，请刷新确认。";
        }
      } catch (_) {
        if (active()) {
          message.className = "error";
          message.textContent = "请求未完成，请重试；保存状态需刷新确认。";
        }
      } finally {
        busy = false;
        if (context) context.setBusy(false);
        controls.forEach((button) => { button.disabled = false; });
      }
    };
    [["测试连接", "test"], ["保存并验证", "save"], ["清除已保存密钥", "clear"]].forEach(([text, kind]) => {
      const button = el("button", { class: kind === "save" ? "btn primary" : "btn", text, type: "button", onclick: () => run(kind) });
      controls.push(button);
      if (host && context && kind === "save") context.actions.appendChild(button);
      else wrap.appendChild(button);
    });
    wrap.appendChild(message);
    wrap.appendChild(el("p", { class: "muted small", text: "密钥只保存在服务器，界面不会回填密钥；测试未通过时不会标记已保存配置可用。测试与保存均会发起一次真实验证请求。" }));
  }
  const processMessage = el("p", { class: "error" });
  let processBusy = false;
  const processControls = [];
  if (state.user && state.user.is_admin && (!host || (cli.unit && cli.unit.configured))) {
    [["启动", "/api/mimo/start"], ["停止", "/api/mimo/stop"]].forEach(([text, path]) => {
      const button = el("button", { class: "btn", text, type: "button", onclick: async () => {
        if (processBusy || !active()) return;
        processBusy = true; processControls.forEach((control) => { control.disabled = true; });
        try {
          const reply = await api(path, { method: "POST", body: "{}" });
          if (active()) { processMessage.className = reply && reply.ok ? "small" : "error"; processMessage.textContent = reply && reply.ok ? "操作已完成。" : (reply && (reply.message || reply.error)) || "操作失败。"; }
        } catch (_) { if (active()) processMessage.textContent = "请求未完成，请重试。"; }
        finally { processBusy = false; processControls.forEach((control) => { control.disabled = false; }); }
      } });
      processControls.push(button); wrap.appendChild(button);
    });
  }
  wrap.appendChild(processMessage);
  wrap.appendChild(el("button", { class: "btn", text: "刷新用量", type: "button", onclick: async () => {
    try {
      const reply = await api("/api/mimo/stats");
      if (active()) {
        const usage = el("pre", { class: "settings-detail", text: reply && reply.ok ? reply.stdout || "暂无用量记录" : "用量暂时不可用。" });
        if (host) processMessage.replaceChildren(usage); else present("MiMoCode 用量", [usage]);
      }
    } catch (_) { if (active()) processMessage.textContent = "用量加载未完成，请重试。"; }
  } }));
  present("MiMoCode 管理", [wrap]);
}

/* ---- 全局设置（用户名旁） ---- */
/* Unified settings entry. */
on("settings-btn", "click", () => openSettings("model"));

on("login-back-btn", "click", () => {
  state.pendingLogin = null;
  $("login-step1").classList.remove("hidden");
  $("login-step2").classList.add("hidden");
  $("login-error").textContent = "";
  resetRecoveryToggle();
});

on("login-form", "submit", async (e) => {
  e.preventDefault();
  $("login-error").textContent = "";
  // 第一阶段：只提交账号密码
  const body = {
    username: ($("login-username") || {}).value || "",
    password: ($("login-password") || {}).value || "",
  };
  const res = await api("/api/login/step", { method: "POST", body: JSON.stringify(body) });
  if (!res.ok) {
    $("login-error").textContent = res.message || res.error || "登录失败";
    return;
  }
  if (res.complete) {
    state.csrf = res.csrf_token;
    await boot();
    return;
  }
  // 需要 2FA
  state.pendingLogin = { pending_id: res.pending_id, username: res.username };
  $("login-step1").classList.add("hidden");
  $("login-step2").classList.remove("hidden");
  $("login-error").textContent = "";
  resetRecoveryToggle();
  const hint = $("login-step2-hint");
  if (hint) hint.textContent = `账号 ${res.username || ""} 已验证，请输入动态验证码`;
  const t = $("login-totp");
  if (t) t.focus();
});

async function submitTotpStage() {
  if (!state.pendingLogin || !state.pendingLogin.pending_id) {
    $("login-error").textContent = "请先输入账号密码";
    return;
  }
  const totp = (($("login-totp") || {}).value || "").trim();
  const rec = (($("login-recovery") || {}).value || "").trim();
  const res = await api("/api/login/totp", {
    method: "POST",
    body: JSON.stringify({
      pending_id: state.pendingLogin.pending_id,
      totp,
      recovery_code: rec,
    }),
  });
  if (!res.ok) {
    $("login-error").textContent = res.message || res.error || "验证失败";
    return;
  }
  state.csrf = res.csrf_token;
  state.pendingLogin = null;
  await boot();
}

on("login-totp-btn", "click", submitTotpStage);
on("login-totp", "keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); submitTotpStage(); }
});

on("logout-btn", "click", async () => {
  const logout = async () => {
    if (typeof closeSettings === "function") closeSettings(true);
    if (typeof closeAccountMenu === "function") closeAccountMenu();
    await api("/api/logout", { method: "POST", body: "{}" });
    state.csrf = ""; state.user = null; state.pendingLogin = null; showLogin();
  };
  if (typeof settingsState !== "undefined" && settingsState.opened && !settingsCanLeave(logout)) return;
  await logout();
});

/* ---- 双重验证 uses the settings security section ---- */
function openTotpManage() { return openSettings("security"); }
on("totp-btn", "click", () => openTotpManage());

/* ---- tabs ---- */
function currentTabFromHash() {
  const h = (location.hash || "").replace(/^#/, "");
  const assetM = h.match(/^assets\/(.+)$/);
  if (assetM) return { tab: "overview", focus: assetM[1], assetView: true };
  const m = h.match(/^(overview|incidents|external|monitor|agent|checks|promconfig|messages|connections|notify|knowledge|permissions|audit|settings)(?:\/(.+))?$/);
  if (m && m[1] === "incidents" && m[2] === "ext") return {tab:"external", focus:"", assetView:false};
  if (m && m[1] === "permissions") return { tab: "agent", focus: "settings", assetView: false };
  if (m && m[1] === "notify" && m[2] === "nodewatch") return { tab: "connections", focus: "nodewatch", assetView: false };
  return m ? { tab: m[1], focus: m[2] || "", assetView: false } : { tab: "overview", focus: "", assetView: false };
}

function setTabHash(tab, focus, assetView) {
  if (assetView && focus) {
    const h = `#assets/${focus}`;
    if (location.hash !== h) history.replaceState(null, "", h);
    return;
  }
  const h = focus ? `#${tab}/${focus}` : `#${tab}`;
  if (location.hash !== h) history.replaceState(null, "", h);
}

function activateTab(tab, focus, assetView) {
  if (tab === "incidents" && focus === "ext") { tab = "external"; focus = ""; }
  if (tab === "permissions") { tab = "agent"; focus = "settings"; }
  if (tab === "notify" && focus === "nodewatch") { tab = "connections"; focus = "nodewatch"; }
  if (tab === "notify" && focus === "channels") {
    focus = "messages";
    queueMicrotask(() => { if (typeof openSettings === "function") openSettings("notifications"); });
  }
  // 旧 hash 兼容：promconfig → 资源-Prometheus，messages → 通知-消息记录，checks → 资源-业务监控
  if (tab === "promconfig") {
    tab = "monitor";
    queueMicrotask(() => setMonitorSub("prom"));
  } else if (tab === "messages") {
    tab = "notify";
    queueMicrotask(() => setNotifySub("messages"));
  } else if (tab === "checks") {
    tab = "monitor";
    queueMicrotask(() => setMonitorSub("checks"));
  }
  const valid = ["overview", "incidents", "external", "monitor", "agent", "connections", "notify", "knowledge", "audit", "settings"];
  if (!valid.includes(tab)) tab = "overview";
  if (tab === "settings" && state.tab !== "settings" && typeof settingsState !== "undefined") {
    settingsState.returnTab = state.tab;
  }
  if (tab !== "agent" && typeof window.suspendAgentWorkbench === "function") window.suspendAgentWorkbench();
  state.tab = tab;
  state.focus = focus || "";
  state.assetView = !!assetView;
  document.querySelectorAll(".tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tab);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.add("hidden"));
  const panel = $("tab-" + tab);
  if (panel) panel.classList.remove("hidden");
  const crumbNames = {
    overview: "系统总览", agent: "Agent 工作台", incidents: "事件", external: "外部任务", monitor: "资源",
    connections: "连接", notify: "通知", knowledge: "知识库", audit: "审计", settings: "设置",
  };
  const crumb = $("page-crumb");
  if (crumb) crumb.textContent = crumbNames[tab] || tab;
  if (tab === "connections") setConnectionsSub(["groups", "creds", "nodewatch"].includes(focus) ? focus : "hosts", false);
  if (tab === "notify") { setNotifySub(focus === "outbox" ? "outbox" : "messages"); state.focus = state.notifySub; }
  setTabHash(tab, state.focus, state.assetView);
  refreshTab();
}

function setMonitorSub(sub) {
  if (!sub) return;
  if (sub === "onboard") sub = "metrics";
  state.monitorSub = sub;
  document.querySelectorAll("#monitor-subnav .subtab").forEach((b) => {
    b.classList.toggle("active", b.dataset.sub === sub);
  });
  ["metrics", "checks", "prom"].forEach((k) => {
    const el = document.getElementById("monitor-sub-" + k);
    if (el) el.classList.toggle("hidden", k !== sub);
  });
}

function setConnectionsSub(sub, updateHash = true) {
  const valid = ["hosts", "groups", "creds", "nodewatch"];
  if (!valid.includes(sub)) sub = "hosts";
  state.connectionsSub = sub;
  document.querySelectorAll("#connections-subnav .subtab").forEach((button) => {
    button.classList.toggle("active", button.dataset.sub === sub);
    button.setAttribute("aria-selected", String(button.dataset.sub === sub));
  });
  valid.forEach((key) => {
    const panel = $("connections-sub-" + key);
    if (panel) panel.classList.toggle("hidden", key !== sub);
  });
  if (state.tab === "connections") {
    state.focus = sub === "hosts" ? "" : sub;
    if (updateHash) setTabHash("connections", state.focus, false);
  }
}

function setNotifySub(sub) {
  if (sub === "nodewatch") { activateTab("connections", "nodewatch"); return; }
  if (sub === "channels") {
    sub = "messages";
    if (typeof openSettings === "function") openSettings("notifications");
  }
  sub = sub === "outbox" ? "outbox" : "messages";
  state.notifySub = sub;
  document.querySelectorAll("#notify-subnav .subtab").forEach((button) => {
    button.classList.toggle("active", button.dataset.sub === sub);
    button.setAttribute("aria-selected", String(button.dataset.sub === sub));
  });
  ["channels", "messages", "outbox"].forEach((key) => {
    const panel = $("notify-sub-" + key);
    if (panel) panel.classList.toggle("hidden", key !== sub);
  });
  if (state.tab === "notify") { state.focus = sub; setTabHash("notify", sub, false); }
}

function setIncidentsSub(sub) {
  if (sub === "ext") { activateTab("external", ""); return; }
  if (!sub) return;
  state.incidentsSub = sub;
  document.querySelectorAll("#incidents-subnav .subtab").forEach((b) => {
    b.classList.toggle("active", b.dataset.sub === sub);
  });
  ["list", "ext"].forEach((k) => {
    const el = document.getElementById("incidents-sub-" + k);
    if (el) el.classList.toggle("hidden", k !== sub);
  });
}

document.addEventListener("click", (e) => {
  const t = e.target.closest(".subtab");
  if (!t) return;
  const nav = t.closest("#monitor-subnav") || t.closest("#notify-subnav") || t.closest("#connections-subnav") || t.closest("#incidents-subnav");
  if (!nav) return;
  if (nav.id === "connections-subnav") {
    setConnectionsSub(t.dataset.sub);
    if (t.dataset.sub === "nodewatch") renderNodeWatch(); else renderConnections();
    return;
  }
  if (nav.id === "monitor-subnav") setMonitorSub(t.dataset.sub);
  else if (nav.id === "incidents-subnav") {
    setIncidentsSub(t.dataset.sub);
    if (t.dataset.sub === "ext") {
      if (typeof initExtFormDom === "function") initExtFormDom();
      renderExtTransactions();
    }
    return;
  }
  else setNotifySub(t.dataset.sub);
  if (nav.id === "monitor-subnav" && t.dataset.sub === "prom") renderPromConfig();
  if (nav.id === "monitor-subnav" && t.dataset.sub === "checks") {
    syncChecksAsset();
    renderChecks();
  }
  if (nav.id === "monitor-subnav" && ["metrics", "onboard"].includes(t.dataset.sub)) renderMonitor();
  if (nav.id === "notify-subnav" && t.dataset.sub === "messages") renderMessages();
  if (nav.id === "notify-subnav" && t.dataset.sub === "outbox") {
    const b = $("notify-outbox-refresh");
    if (b) b.click();
  }
  if (nav.id === "notify-subnav" && t.dataset.sub === "nodewatch") renderNodeWatch();
});

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    if (btn.dataset.tab === "monitor") setMonitorSub("metrics");
    activateTab(btn.dataset.tab, btn.dataset.focus || "");
    const sb = $("sidebar");
    if (sb && window.matchMedia("(max-width: 819px)").matches) closeSidebarDrawer();
  });
});

/* ── 侧栏：折叠记忆 + 移动端抽屉 ── */
function applySidebarCollapsed(collapsed) {
  const sb = $("sidebar");
  if (!sb) return;
  sb.classList.toggle("collapsed", collapsed);
  const toggle = $("sidebar-toggle");
  if (toggle) {
    toggle.setAttribute("aria-label", collapsed ? "展开侧栏" : "折叠侧栏");
    toggle.title = collapsed ? "展开侧栏" : "折叠侧栏";
    const path = toggle.querySelector("path");
    if (path) path.setAttribute("d", collapsed ? "M10 6l6 6-6 6" : "M15 6l-6 6 6 6");
  }
  try { localStorage.setItem("ayana.sidebar.collapsed", collapsed ? "1" : "0"); } catch (_) {}
}
function closeSidebarDrawer() {
  $("sidebar")?.classList.remove("drawer-open");
  const scrim = $("sidebar-scrim");
  if (scrim) { scrim.classList.remove("visible"); scrim.hidden = true; }
}
on("sidebar-toggle", "click", () => {
  const sb = $("sidebar");
  if (sb) applySidebarCollapsed(!sb.classList.contains("collapsed"));
});
on("sidebar-drawer-toggle", "click", () => {
  const sb = $("sidebar"), scrim = $("sidebar-scrim");
  if (!sb) return;
  sb.classList.add("drawer-open");
  if (scrim) { scrim.hidden = false; scrim.classList.add("visible"); }
});
on("sidebar-scrim", "click", closeSidebarDrawer);
on("top-settings-btn", "click", () => { if (typeof openSettings === "function") openSettings("model"); });
(function initSidebar() {
  let saved = null;
  try { saved = localStorage.getItem("ayana.sidebar.collapsed"); } catch (_) {}
  const narrow = window.matchMedia("(max-width: 1279px)").matches;
  applySidebarCollapsed(saved === "1" || (saved === null && narrow));
  window.addEventListener("resize", () => {
    if (!window.matchMedia("(max-width: 819px)").matches) closeSidebarDrawer();
  });
})();

window.addEventListener("hashchange", () => {
  const { tab, focus, assetView } = currentTabFromHash();
  if (tab !== state.tab || (focus || "") !== (state.focus || "") || !!state.assetView !== !!assetView) {
    activateTab(tab, focus, assetView);
  }
});
window.addEventListener("popstate", () => {
  const { tab, focus, assetView } = currentTabFromHash();
  activateTab(tab, focus, assetView);
});

async function boot() {
  const me = await api("/api/me");
  if (!me.ok) {
    // 未登录：先看是否开放 Token 注册（必须 setup_state=pending）
    try {
      const st = await api("/api/setup/status");
      if (st && st.register_open) {
        showSetupRegister(st.token_hint || "");
        return;
      }
    } catch (_) {}
    showLogin();
    return;
  }
  state.user = me.user;
  state.agentMode = me.agent_mode || "mimo";
  state.csrf = me.csrf_token || state.csrf;
  // 版本取服务端 health，不硬编码
  try {
    const h = await fetch("/health").then(r => r.json());
    state.version = "v" + (h.version || "unknown");
  } catch { state.version = "v?"; }
  // 首登强制改密：在改密完成前不得进入业务界面
  if (me.user && me.user.must_change_password) {
    showPasswordChange(true);
    return;
  }
  showMain();
  await loadMeta();
}

async function loadMeta() {
  const assets = await api("/api/assets");
  if (assets.ok) state.assets = assets.assets || [];
}

function fillSelect(id, opts) {
  const s = $(id);
  if (!s) return;
  s.innerHTML = "";
  (opts || []).forEach((o) => {
    const op = document.createElement("option");
    op.value = o.v;
    op.textContent = o.t;
    if (o.disabled) op.disabled = true;
    s.appendChild(op);
  });
}

async function refreshTab() {
  if (state.tab === "overview") await renderOverview();
  if (state.tab === "assets") await renderAssets();
  if (state.tab === "incidents") await renderIncidents();
  if (state.tab === "external") { initExtFormDom(); await renderExtTransactions(); }
  if (state.tab === "monitor") {
    if (state.monitorSub === "prom") await renderPromConfig();
    else if (state.monitorSub === "checks") {
      syncChecksAsset();
      await renderChecks();
    }
    else await renderMonitor();
  }
  if (state.tab === "connections") {
    if (state.connectionsSub === "nodewatch") await renderNodeWatch(); else await renderConnections();
  }
  if (state.tab === "agent" && typeof window.renderAgentWorkbench === "function") {
    await window.renderAgentWorkbench();
    if (state.tab === "agent" && state.focus === "settings" && typeof window.openAgentSettings === "function") {
      state.focus = ""; setTabHash("agent", "", false);
      await window.openAgentSettings();
    }
  }
  if (state.tab === "notify") {
    if (state.notifySub === "messages") await renderMessages();
    else await renderNotify();
  }
  if (state.tab === "knowledge") await renderKnowledge();
  if (state.tab === "audit") await renderAudit();
  if (state.tab === "settings" && typeof window.enterSettingsTab === "function") {
    await window.enterSettingsTab(state.focus || "");
  }
}

function syncChecksAsset() {
  const sel = $("chk-asset");
  if (!sel) return;
  // 默认跟随资源页当前主机，无需重复选择
  if (monitorState.host && !sel.dataset.formDraft) sel.value = monitorState.host;
}

/* ---- 统一健康状态 ---- */
function computeAssetHealth(asset, openIncs) {
  // 优先 host_health_dot（小圆点统一语义），其次 backend health
  const dot = asset.health_dot || {};
  const h = asset.health || {};
  const openCount = openIncs.filter((i) => i.asset_id === asset.id).length;
  const map = {
    healthy: { health: "正常", healthCls: "ok" },
    unhealthy: { health: "异常", healthCls: "bad" },
    degraded: { health: "降级", healthCls: "warn" },
    stale: { health: "观测过期", healthCls: "warn" },
    unknown: { health: "观测不全", healthCls: "warn" },
  };
  const m = map[h.state] || map.unknown;
  return {
    openCount,
    hasProbe: (h.coverage || "").startsWith("required"),
    health: dot.label || h.label || m.health,
    healthCls: dot.cls || m.healthCls,
    coverage: h.coverage || "无探测项",
    coverageCls: h.state === "healthy" ? "ok" : "warn",
    probeState: dot.state || h.state,
  };
}

function computeObjectStatus(obj, assetId, incByObj) {
  // 无 required check / 无观测 → 未观测，不得「正常」
  const keys = [
    `${assetId}/${obj.id}`,
    `${assetId}/${obj.name}`,
    `${assetId}/${assetId}:${obj.kind}:${obj.name}`,
  ];
  const hit = keys.map((k) => incByObj[k]).find(Boolean);
  if (hit) return { label: "异常", cls: "bad", inc: hit };
  return { label: "未观测", cls: "warn", inc: null };
}

/** 标准对象行：登记对象 + 外部探测统一成表格行 */
function buildMonitorRows(asset, incByObj) {
  const rows = [];
  (asset.objects || []).forEach((o) => {
    const st = computeObjectStatus(o, asset.id, incByObj);
    const cfg = o.unit || o.container || (o.port ? `${o.port}/${o.protocol}` : (o.external_probe || "-"));
    rows.push({
      name: o.name,
      kind: o.kind,
      cfg,
      label: st.label,
      cls: st.cls,
      inc: st.inc,
    });
  });
  // 黑盒 probe 汇总（未对应登记对象且有明确状态时补一行）
  const probe = asset.probe || {};
  const hasProbeObj = (asset.objects || []).some(
    (o) => o.kind === "probe" || o.external_probe
  );
  if (!hasProbeObj && (probe.state === "ok" || probe.state === "fail")) {
    const ok = probe.state === "ok";
    rows.push({
      name: "blackbox",
      kind: "probe",
      cfg: "probe_success",
      label: ok ? "正常" : "异常",
      cls: ok ? "ok" : "bad",
      inc: null,
    });
  }
  return rows;
}

function renderMonitorTable(asset, incByObj) {
  const rows = buildMonitorRows(asset, incByObj);
  if (!rows.length) return null;
  const table = el("table");
  table.appendChild(el("tr", {}, [
    el("th", { text: "对象" }), el("th", { text: "类型" }),
    el("th", { text: "配置" }), el("th", { text: "状态" }),
  ]));
  rows.forEach((r) => {
    table.appendChild(el("tr", {}, [
      el("td", { text: r.name }),
      el("td", { class: "muted small", text: r.kind }),
      el("td", { class: "muted small", text: r.cfg }),
      el("td", {}, [badge(r.label, r.cls)]),
    ]));
  });
  return table;
}

function buildIncIndex(openIncs) {
  const idx = {};
  openIncs.forEach((i) => {
    const keys = [
      `${i.asset_id}/${i.object_id}`,
      `${i.asset_id}/${i.asset_id}:service:${i.object_id}`,
      `${i.asset_id}/${i.asset_id}:container:${i.object_id}`,
      `${i.asset_id}/${i.asset_id}:port:${i.object_id}`,
      `${i.asset_id}/${i.asset_id}:probe:${i.object_id}`,
    ];
    keys.forEach((k) => { idx[k] = i; });
  });
  return idx;
}

/** 总览 — 运维指挥中心：状态 → 待办 → Agent 活动 → MAGI / 基础设施 */
async function renderOverview() {
  if (state._overviewLoading) return;
  state._overviewLoading = true;
  try {
    const [res, sessRes] = await Promise.all([
      api("/api/overview"),
      api("/api/agent/sessions?limit=5").catch(() => ({ ok: false })),
    ]);
    if (!res.ok) return;
    const root = $("overview-root") || $("overview-grid");
    root.innerHTML = "";
    const hr = res.health_ratio || {};
    const openIncs = res.open_incidents || [];
    const needHuman = res.need_human || [];
    const openN = openIncs.length;
    const humanN = needHuman.length;
    const pendingN = (res.pending_actions || 0) + (res.unknown_actions || 0);
    const src = res.sources || {};
    const promBad = src.prometheus_unhealthy || 0;
    const sessions = (sessRes && sessRes.ok && (sessRes.sessions || [])) || [];
    const businessTotals = (res.assets || []).reduce((sum, asset) => {
      const business = asset.business_summary || {};
      ["total", "healthy", "unknown", "failed"].forEach((key) => { sum[key] += Number(business[key]) || 0; });
      return sum;
    }, { total: 0, healthy: 0, unknown: 0, failed: 0 });
    const badHosts = (res.assets || []).filter((a) => {
      const st = (a.health && a.health.state) || "";
      const ds = (a.health_dot && a.health_dot.state) || "";
      return st === "unhealthy" || st === "degraded" || st === "stale"
        || ds === "bad" || ds === "warn" || ds === "collect_error";
    });

    /* 状态胶囊：正常 / 存在异常 / 需人工介入 / 暂无数据 */
    const hasData = (hr.total || 0) > 0 || openN > 0 || (res.assets || []).length > 0;
    let pill = { text: "运行正常", cls: "ok" };
    if (!hasData) pill = { text: "暂无数据", cls: "dim" };
    else if (humanN) pill = { text: "需人工介入", cls: "bad" };
    else if (openN || badHosts.length || promBad) pill = { text: "存在异常", cls: "warn" };
    else if ((hr.total || 0) === 0) pill = { text: "暂无数据", cls: "dim" };
    if (res.summary) pill = {text:res.summary.label, cls:res.summary.state};

    const head = el("div", { class: "ov-head" }, [
      el("div", {}, [
        el("h1", { text: "系统总览" }),
        el("div", { class: "ov-sub", text: "基础设施与自治运维状态" }),
      ]),
      el("span", { class: "status-pill " + pill.cls, text: pill.text }),
    ]);
    root.appendChild(head);

    /* 指标条：系统健康 / 活跃事件 / 待处理 / Agent（六态） */
    const ag = res.agent_state || null;
    let agentVal;
    if (ag && ag.label) {
      agentVal = { text: ag.label, cls: ag.cls || "" };
    } else {
      // 兼容旧后端：缺失 agent_state 时才回退 remote_status 粗判
      const agentRunning = sessions.some((s) => {
        const rs = String(s.remote_status || s.status || "");
        return rs === "running" || rs === "active" || rs === "busy";
      });
      agentVal = { text: "未接入", cls: "dim" };
      if (sessions.length) agentVal = { text: "就绪", cls: "ok" };
      if (agentRunning) agentVal = { text: "执行中", cls: "warn" };
      if (humanN) agentVal = { text: "需人工", cls: "bad" };
    }
    const tile = (label, value, cls) => el("div", { class: "ov-tile" }, [
      el("div", { class: "ov-tile-label", text: label }),
      el("div", { class: "ov-tile-value " + cls, text: value }),
    ]);
    const tiles = el("div", { class: "ov-tiles" }, [
      tile("业务监测", res.monitoring ? res.monitoring.label : (hr.label || "暂无数据"), res.monitoring ? res.monitoring.state : "dim"),
      tile("活跃事件", String(openN), openN ? "warn" : ""),
      el("button", {type:"button", class:"ov-tile ov-tile-button", onclick:openPendingExecutions}, [
        el("div", {class:"ov-tile-label", text:"待处理执行"}),
        el("div", {class:"ov-tile-value" + (res.attention_count ? " warn" : ""), text:String(res.attention_count ?? humanN + pendingN)}),
      ]),
      el("div", { class: "ov-tile" }, [
        el("div", { class: "ov-tile-label", text: "Agent" }),
        el("div", { class: "ov-tile-value " + agentVal.cls, text: agentVal.text }),
        el("div", {class:"muted small", text:res.agent_service ? res.agent_service.label : "运行服务待确认"}),
        el("div", {class:"muted small", text:ag && ag.detail || ""}),
      ]),
    ]);
    root.appendChild(tiles);
    if (res.monitoring) root.appendChild(el("p", {class:"muted small", text:`监测主机 ${res.monitoring.total} 台 · 正常 ${res.monitoring.healthy} · 异常 ${res.monitoring.failed} · 未观测完整 ${res.monitoring.unknown}`}));

    /* 需要关注：人工待办 + 异常主机（异常优先） */
    const attention = el("div", { class: "ov-card" });
    const attHead = el("div", { class: "ov-card-head" }, [el("h2", { text: "需要关注" })]);
    const workItems = res.attention_items || needHuman.map(i => ({title:i.title, incident_id:i.id, reasons:["需要人工处理"]}));
    const attN = workItems.length + badHosts.length;
    if (attN) attHead.appendChild(el("span", { class: "badge warn", text: attN + " 项" }));
    attention.appendChild(attHead);
    if (!attN) {
      attention.appendChild(el("div", { class: "ov-empty", text: "当前没有待人工处理事项。" }));
    } else {
      workItems.forEach((i) => {
        attention.appendChild(el("div", {
          class: "ov-row", onclick: () => i.session_id ? openSessionExecution(i.session_id) : openIncidentDetail(i.incident_id),
        }, [
          el("div", { class: "ov-row-icon", text: "⚠", style: "color:var(--warn)" }),
          el("div", { class: "ov-row-main" }, [
            el("div", { class: "ov-row-title", text: zh(i.title || "") }),
            el("div", { class: "ov-row-sub", text:(i.reasons || []).join("；") }),
          ]),
          badge("待关注", "warn"),
        ]));
      });
      badHosts.forEach((a) => {
        const h = computeAssetHealth(a, openIncs);
        attention.appendChild(el("div", {
          class: "ov-row", onclick: () => {
            setMonitorSub("metrics");
            activateTab("monitor", "");
            monitorState.host = a.id;
            renderMonitor();
          },
        }, [
          el("div", { class: "ov-row-icon", text: "⚠", style: "color:var(--warn)" }),
          el("div", { class: "ov-row-main" }, [
            el("div", { class: "ov-row-title", text: `${a.id} · ${a.display_name}` }),
            el("div", { class: "ov-row-sub", text: h.coverage || "" }),
          ]),
          badge(h.health, h.healthCls),
        ]));
      });
    }
    root.appendChild(attention);

    /* Agent 最近活动 */
    const act = el("div", { class: "ov-card" });
    act.appendChild(el("div", { class: "ov-card-head" }, [el("h2", { text: "Agent 最近活动" })]));
    if (!sessions.length) {
      act.appendChild(el("div", { class: "ov-empty", text: "暂无最近任务记录。" }));
    } else {
      sessions.slice(0, 3).forEach((s) => {
        // 任务态是事实源；会话 status=open 不等于 Agent 在跑
        const ts = String(s.task_state || "");
        const label = s.task_state_label
          || { open: "待命", active: "待命", running: "任务执行中", done: "已完成", closed: "已完成", archived: "已归档", paused: "已暂停", failed: "失败" }[String(s.status || "open")]
          || s.status || "";
        const cls = (ts === "running" || ts === "queued") ? "info"
          : (ts === "interrupted" || ts === "unknown") ? "block"
          : ts === "failed" ? "bad" : ts === "idle" ? "ok" : "dim";
        const busy = (ts === "running" || ts === "queued");
        act.appendChild(el("div", {
          class: "ov-row", onclick: () => activateTab("agent", ""),
        }, [
          el("div", { class: "ov-row-icon", text: busy ? "◉" : "✓", style: busy ? "color:var(--info)" : "color:var(--ok)" }),
          el("div", { class: "ov-row-main" }, [
            el("div", { class: "ov-row-title", text: s.title || "(未命名会话)" }),
            el("div", { class: "ov-row-sub", text: `${label}${s.open_incident_count ? " · 关联事件 " + s.open_incident_count : ""}` }),
          ]),
          badge(label, cls),
        ]));
      });
    }
    root.appendChild(act);

    /* MAGI 健康状态 */
    const magi = el("div", { class: "ov-card" });
    const magiHead = el("div", { class: "ov-card-head" }, [el("h2", { text: "MAGI 健康状态" })]);
    if (hr.total) magiHead.appendChild(el("span", { class: "muted small", text: `${hr.healthy} / ${hr.total} 正常` }));
    magi.appendChild(magiHead);
    const sources = (hr.sources || []);
    const magiWrap = el("div", { class: "ov-magi" });
    if (!sources.length) {
      magi.appendChild(el("div", { class: "ov-empty", text: "暂无监控数据；未接入指标来源时不推断健康状态。" }));
    } else {
      sources.forEach((s) => {
        const empty = !s.total;
        const cls = empty ? "dim" : s.state === "ok" ? "ok" : s.state === "warn" ? "warn" : s.state === "bad" ? "bad" : "dim";
        magiWrap.appendChild(el("div", { class: "ov-magi-cell " + cls }, [
          el("div", { class: "ov-magi-icon", text: cls === "ok" ? "✓" : cls === "warn" ? "⏱" : cls === "bad" ? "⚠" : "?" }),
          el("div", { text: (s.code || "").split("-")[0] || s.label || "" }),
          el("div", { class: "muted small", text: empty ? "暂无数据" : `${s.healthy}/${s.total}` , style: "letter-spacing:0;font-family:inherit" }),
        ]));
      });
      magi.appendChild(magiWrap);
    }
    root.appendChild(magi);

    /* 基础设施概况：节点守望 + 采集概况 */
    const infra = el("div", { class: "ov-card" });
    infra.appendChild(el("div", { class: "ov-card-head" }, [el("h2", { text: "基础设施概况" })]));
    const nw = res.node_watch || { level: "off", peers: [] };
    const nwCls = { ok: "ok", warn: "warn", bad: "bad", off: "dim" }[nw.level] || "dim";
    const nwText = nw.level === "off" ? "未启用" : nw.level === "ok" ? "在线" : nw.level === "bad" ? "异常" : "关注";
    infra.appendChild(el("div", { class: "ov-row", onclick: () => activateTab("connections", "nodewatch"), style: "cursor:pointer" }, [
      el("div", { class: "ov-row-main" }, [
        el("div", { class: "ov-row-title", text: "节点守望" }),
        el("div", { class: "ov-row-sub", text: nw.level === "off" ? "尚未开启节点守望，可到「连接 → 节点守望」配对。" : `对端 ${(nw.peers || []).length} 个` }),
      ]),
      badge(nwText, nwCls),
    ]));
    infra.appendChild(el("div", { class: "ov-row" }, [
      el("div", { class: "ov-row-main" }, [
        el("div", { class: "ov-row-title", text: "Prometheus 采集" }),
        el("div", { class: "ov-row-sub", text: src.prometheus_error ? "Prometheus 不可达；原生检查仍独立运行。" : `${src.prometheus_targets ?? 0} 个目标 · ${promBad} 个异常` }),
      ]),
      badge(src.prometheus_error ? "未接入" : promBad ? "有异常" : "正常", src.prometheus_error ? "dim" : promBad ? "bad" : "ok"),
    ]));
    if (businessTotals.total) {
      infra.appendChild(el("div", { class: "ov-row" }, [
        el("div", { class: "ov-row-main" }, [
          el("div", { class: "ov-row-title", text: "业务检查" }),
          el("div", { class: "ov-row-sub", text: `${businessTotals.healthy} 项正常，${businessTotals.failed} 项异常，${businessTotals.unknown} 项未确定` }),
        ]),
        badge(businessTotals.failed ? "有异常" : businessTotals.unknown ? "待观察" : "正常", businessTotals.failed ? "bad" : businessTotals.unknown ? "warn" : "ok"),
      ]));
    }
    root.appendChild(infra);
  } finally {
    state._overviewLoading = false;
  }
}

/** 节点守望总览卡：对端在线情况 + 心跳周期 */
function buildNodeWatchCard(nw) {
  const card = el("div", { class: "card", style: "margin-bottom:16px" });
  card.appendChild(el("h2", { text: "节点守望" }));
  const data = nw || { level: "off", peers: [] };
  const levelCls = { ok: "ok", warn: "warn", bad: "bad", off: "dim" }[data.level] || "dim";
  const roleBits = [];
  if (data.send_enabled) roleBits.push(`发送 · 间隔 ${data.interval_sec ?? 60}s`);
  if (data.recv_enabled) roleBits.push(`接收 · 超时 ${data.timeout_sec ?? 180}s`);
  const roleText = roleBits.length ? roleBits.join(" / ") : "未启用";
  card.appendChild(el("div", {
    style: "display:flex;justify-content:space-between;align-items:center;margin-bottom:8px",
  }, [
    el("div", { class: "muted small", text: roleText }),
    badge(data.level === "off" ? "未启用" : data.level === "ok" ? "在线" : data.level === "bad" ? "异常" : "关注", levelCls),
  ]));

  const peers = data.peers || [];
  if (!peers.length && data.send_enabled) {
    const last = data.last_send || {};
    const okCls = last.ok === true ? "ok" : last.ok === false ? "bad" : "dim";
    const okText = last.ok === true ? "发送正常" : last.ok === false ? "发送失败" : "等待首次发送";
    card.appendChild(el("div", {
      style: "display:flex;justify-content:space-between;align-items:center;padding:8px 0",
    }, [
      el("div", {}, [
        el("div", { text: data.send_node_id || "对端", style: "font-size:14px" }),
        el("div", { class: "muted small", text: data.send_target || "未设置目标地址" }),
      ]),
      badge(okText, okCls),
    ]));
  } else if (!peers.length) {
    card.appendChild(el("p", {
      class: "muted small",
      text: data.level === "off" ? "尚未开启节点守望，可到「连接 → 节点守望」配对。" : "还没有对端记录，完成配对后会出现在这里。",
    }));
  } else {
    peers.forEach((p) => {
      const age = p.last_seen_at ? Math.max(0, Math.round(Date.now() / 1000 - Number(p.last_seen_at))) : null;
      const statusCls = p.status === "online" ? "ok" : p.status === "down" || p.incident_open ? "bad" : "warn";
      const statusText = p.status === "online" ? "在线" : p.status === "down" ? "失联" : p.status === "suspect" ? "可疑" : "未知";
      card.appendChild(el("div", {
        style: "display:flex;justify-content:space-between;align-items:center;padding:8px 0;border-bottom:1px solid var(--line);cursor:pointer",
        onclick: () => {
          activateTab("connections", "nodewatch");
        },
      }, [
        el("div", {}, [
          el("div", { text: String(p.node_id || "?"), style: "font-size:14px" }),
          el("div", {
            class: "muted small",
            text: age == null ? "尚未收到心跳" : `最近心跳 ${age < 90 ? age + " 秒前" : Math.round(age / 60) + " 分钟前"}`,
          }),
        ]),
        badge(statusText, statusCls),
      ]));
    });
  }
  return card;
}

/** 系统健康度卡片：唯一分数 + MAGI 三行分项拆解（非独立评分） */
function buildHealthRatioCard(hr) {
  const card = el("div", { class: "card health-ratio-card" });
  const ratio = hr.ratio;
  const label = hr.label || "—";
  const colorCls = hr.color || "dim";
  const healthy = hr.healthy ?? 0;
  const total = hr.total ?? 0;
  const hasRatio = ratio != null && total > 0;

  // 顶栏：标题 + 状态角标
  const head = el("div", { class: "hr-head" }, [
    el("div", { class: "hr-title", text: "系统健康度" }),
  ]);
  const st = hasRatio
    ? (ratio >= 100 ? { t: "全部正常", c: "ok" } : ratio >= 90 ? { t: "轻微波动", c: "warn" } : { t: "存在异常", c: "warn" })
    : { t: "暂无数据", c: "dim" };
  if (hasRatio && ratio < 70) st.t = "存在异常";
  if (hasRatio && colorCls === "bad") { st.t = "存在异常"; st.c = "bad"; }
  head.appendChild(el("div", { class: "hr-badge " + st.c, text: st.t }));
  card.appendChild(head);

  // 大数字
  card.appendChild(el("div", { class: "hr-val " + colorCls, text: label }));

  // 主进度条
  const pct = hasRatio ? Math.max(0, Math.min(100, ratio)) : 0;
  const bar = el("div", { class: "hr-bar" });
  bar.appendChild(el("div", {
    class: "hr-bar-fill " + colorCls,
    style: `width:${hasRatio ? pct : 0}%`,
  }));
  card.appendChild(bar);

  card.appendChild(el("div", {
    class: "hr-count",
    text: hasRatio ? `健康监控项 ${healthy} / ${total}` : "暂无监控项",
  }));

  card.appendChild(el("div", { class: "hr-sep" }));

  // MAGI 三行：标签+分数在上，整行细条在下；加总 = 主分数
  (hr.sources || []).forEach((s) => {
    const empty = !s.total;
    const spct = empty ? 0 : Math.round((s.healthy * 100) / s.total);
    const cls = empty ? "dim" : s.state === "ok" ? "ok" : s.state === "warn" ? "warn" : s.state === "bad" ? "bad" : "dim";
    const row = el("div", { class: "hr-magi-item" + (empty ? " na" : "") });
    const meta = el("div", { class: "hr-magi-meta" });
    meta.appendChild(el("div", {
      class: "hr-magi-name",
      text: `${s.code} · ${s.label}`,
    }));
    meta.appendChild(el("div", {
      class: "hr-magi-frac",
      text: empty ? "—" : `${s.healthy}/${s.total}`,
    }));
    row.appendChild(meta);
    const mini = el("div", { class: "hr-mini" });
    mini.appendChild(el("div", {
      class: "hr-mini-fill " + cls,
      style: `width:${empty ? 0 : (spct === 0 ? 0 : Math.max(spct, 4))}%`,
    }));
    row.appendChild(mini);
    card.appendChild(row);
  });

  card.appendChild(el("div", { class: "hr-sep" }));
  card.appendChild(el("div", {
    class: "hr-sync",
    text: "系统同步率 · SYSTEM SYNC RATIO",
  }));
  return card;
}

function tile(label, value, sub, badgeCls, badgeText) {
  const t = el("div", { class: "tile" }, [
    el("div", { class: "label", text: label }),
    el("div", { class: "value", text: value }),
  ]);
  if (sub) t.appendChild(el("div", { class: "sub", text: sub }));
  if (badgeText) t.appendChild(badge(badgeText, badgeCls));
  return t;
}

async function renderAssets() {
  const res = await api("/api/assets");
  if (!res.ok) return;
  const root = $("assets-list");
  root.innerHTML = "";
  const incRes = await api("/api/incidents?status=open");
  const openIncs = (incRes && incRes.ok && incRes.incidents) || [];
  const incByObj = buildIncIndex(openIncs);
  const focusId = state.focus;

  if (!focusId) {
    activateTab("overview", "", false);
    return;
  }

  const a = (res.assets || []).find((x) => x.id === focusId);
  root.appendChild(el("div", { style: "margin-bottom:12px" }, [
    el("button", {
      class: "btn", text: "< 返回总览",
      onclick: () => activateTab("overview", "", false),
    }),
  ]));
  if (!a) {
    root.appendChild(el("div", { class: "card muted", text: `未找到资产 ${focusId}` }));
    return;
  }

  const h = computeAssetHealth(a, openIncs);
    const card = el("div", { class: "card" });
    const head = el("div", { style: "display:flex;justify-content:space-between;align-items:center" });
    head.appendChild(el("h2", { text: `${a.id} · ${a.display_name}` }));
    const badges = el("div", { style: "display:flex;gap:8px" }, [
      badge(h.health, h.healthCls),
      badge(h.coverage, h.coverageCls),
    ]);
    head.appendChild(badges);
    card.appendChild(head);
    card.appendChild(el("p", {
      class: "muted small",
      text: `read=${a.read_alias} write=${a.write_alias} host_id=${a.expected_host_id || "未登记"}`,
    }));

    const table = renderMonitorTable(a, incByObj);
    if (table) card.appendChild(table);

    const actions = el("div", { class: "row-actions", style: "margin-top:12px" }, [
      el("button", {
        class: "btn", text: "只读调查",
        onclick: async () => {
          const r = await api(`/api/assets/${a.id}/investigate`, {
            method: "POST",
            body: JSON.stringify({ capability: "asset.summary" }),
          });
          showModal("调查结果", [el("pre", { text: JSON.stringify(r, null, 2) })]);
        },
      }),
      el("button", {
        class: "btn", text: "探测状态",
        onclick: async () => {
          const r = await api(`/api/prom/probe?asset=${encodeURIComponent(a.id)}`);
          showModal("Prometheus 探测", [el("pre", { text: JSON.stringify(r, null, 2) })]);
        },
      }),
    ]);
    card.appendChild(actions);
    root.appendChild(card);
}

/** 故障闭环摘要：问题 → 处置 → 验证 → 恢复 */
function loopOutcome(inc) {
  const generation = Number(inc.generation || 1);
  const recovery = inc.recovery || {};
  const proof = recovery.evidence || {};
  const outcome = inc.outcome || "";
  const recovered = inc.status === "resolved" && outcome === "recovered" && recovery.confirmed === true
    && Number(recovery.generation) === generation && Number(proof.generation) === generation && proof.verdict === "green";
  const operations = ((inc.host_exec || {}).operations || []).filter(op => Number(op.generation) === generation);
  const needHuman = inc.status === "open" && !!inc.need_human;
  let recoverLabel = "处理中";
  let recoverCls = "warn";
  if (inc.status === "closed") {
    recoverLabel = "已关闭（未证实恢复）";
    recoverCls = "dim";
  } else if (recovered) {
    recoverLabel = "已恢复";
    recoverCls = "ok";
  } else if (inc.status === "resolved" || outcome === "recovered") {
    recoverLabel = "已解决（恢复证据待核对）";
    recoverCls = "warn";
  } else if (outcome === "closed_unverified") {
    recoverLabel = "已关闭（未证实恢复）";
    recoverCls = "dim";
  } else if (needHuman) {
    recoverLabel = "需人工";
    recoverCls = "bad";
  } else if (outcome === "unrecovered") {
    recoverLabel = "未恢复";
    recoverCls = "bad";
  } else if (outcome === "unknown") {
    recoverLabel = "结论未知";
    recoverCls = "warn";
  }
  return {
    problem: inc.title || "",
    assetObject: `${inc.asset_id || "?"}/${inc.object_id || "?"}`,
    operations,
    lastExec: operations[0] || null,
    nativeTask: inc.native_task || null,
    recovery,
    legacyLoop: inc.legacy_loop || null,
    recovered,
    recoverLabel,
    recoverCls,
    outcome,
    generation,
    needHuman,
    needReason: needHuman ? inc.need_human_reason || "" : "",
  };
}

function renderLoopSteps(loop, sum) {
  const wrap = el("div", {
    style: "display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:8px;margin-top:12px",
  });
  const step = (title, text, cls) => {
    const c = el("div", {
      style: "background:rgba(255,255,255,.03);border:1px solid var(--line);border-radius:10px;padding:10px 12px",
    }, [
      el("div", { class: "muted small", text: title, style: "margin-bottom:4px" }),
      el("div", { text: text || "—", style: "font-size:13px;line-height:1.4" }),
    ]);
    if (cls) c.appendChild(el("div", { style: "margin-top:6px" }, [badge(cls.label, cls.cls)]));
    return c;
  };

  const operation = loop.lastExec;
  const task = loop.nativeTask;
  const proof = loop.recovery && loop.recovery.evidence;
  const checks = proof && Array.isArray(proof.checks) ? proof.checks : [];
  wrap.appendChild(step(
    "出现了什么问题",
    `${loop.problem} · ${loop.assetObject}`,
    null
  ));
  wrap.appendChild(step(
    "处理进度",
    task ? task.task_state_label || task.task_state || "状态待确认" : "未关联本代原生会话",
    null
  ));
  const operationNames = {done:"执行完成",failed:"执行失败",unknown:"结果待核对",claimed:"已派发，结果待确认",released:"已释放"};
  wrap.appendChild(step(
    "本次执行",
    operation ? (operation.command || operation.action_key || "主机命令")
      + (operation.account_group ? ` · 账号组 ${operation.account_group}` : "")
      + (operation.account ? ` · ${operation.account}` : "") : "暂无本代执行记录",
    operation ? {label:operationNames[operation.status] || "状态待核对",cls:operation.status === "done" ? "ok" : operation.status === "failed" ? "bad" : "warn"} : null
  ));
  wrap.appendChild(step(
    "恢复证据",
    loop.recovered ? (checks.map(check => check.check_id || check.contract || "监控观察").join("、") || "监控验证通过")
      + ` · 第 ${loop.generation} 代 · ${fmtTime(loop.recovery.recorded_at)}` : "尚无本次故障的恢复证据",
    loop.recovered ? {label:"证据已记录",cls:"ok"} : null
  ));
  wrap.appendChild(step(
    "是否恢复",
    loop.needHuman ? (loop.needReason || "需人工介入") : loop.recoverLabel,
    { label: loop.recoverLabel, cls: loop.recoverCls }
  ));
  const legacy = loop.legacyLoop && loop.legacyLoop.snapshot;
  if (legacy) wrap.appendChild(el("details", {style:"grid-column:1/-1",class:"muted small"}, [
    el("summary", {text:"旧调度记录（已退役，仅供追溯）"}),
    el("p", {text:`历史状态：${legacy.status || "未知"} · 记录代次：${legacy.generation || "未知"}`
      + (legacy.stop_reason ? ` · 原因：${legacy.stop_reason}` : "") + "。此记录不参与当前执行或恢复判断。"}),
  ]));
  return wrap;
}

const incidentListState = {status:"active", query:"", offset:0, limit:30, version:0};
async function renderIncidents() {
  const view = incidentListState, version = ++view.version;
  const params = new URLSearchParams({status:view.status, query:view.query, offset:String(view.offset), limit:String(view.limit)});
  const res = await api("/api/loops?" + params);
  if (version !== view.version) return;
  const root = $("incidents-list");
  root.innerHTML = "";
  const toolbar = el("div", {class:"list-toolbar"});
  toolbar.appendChild(el("h2", {text:"事件"}));
  [["active","未解决"],["history","历史"],["all","全部"]].forEach(([value,label]) => toolbar.appendChild(el("button", {
    type:"button", class:"btn small"+(view.status===value ? " primary" : ""), text:label,
    onclick:()=>{view.status=value; view.offset=0; renderIncidents();},
  })));
  const search = el("input", {type:"search", placeholder:"搜索问题、主机或服务", value:view.query, "aria-label":"搜索事件"});
  const find = ()=>{view.query=search.value.trim(); view.offset=0; renderIncidents();};
  search.onkeydown=e=>{if(e.key==="Enter") find();};
  toolbar.appendChild(search);
  toolbar.appendChild(el("button", {class:"btn small", text:"搜索", onclick:find}));
  root.appendChild(toolbar);
  if (!res.ok) {root.appendChild(el("p", {class:"error", text:"事件暂时无法读取，请重试。"}));return;}
  const list=res.loops || [];
  if (!list.length) root.appendChild(emptyState(view.status==="active" ? "当前没有未解决事件" : "没有匹配的事件", "可切换历史记录或调整搜索条件。"));
  else {
    const table=el("table", {class:"table incident-table"});
    table.appendChild(el("thead", {}, [el("tr", {}, ["问题","对象","本次事件结果","处理进度","发生时间 / 持续",""].map(text=>el("th",{text})))]));
    const body=el("tbody");
    list.forEach(inc=>{
      const result=loopOutcome(inc), start=inc.occurrence_started_at || inc.created_at;
      const end=inc.status==="open" ? Date.now()/1000 : inc.resolved_at;
      const duration=end && start ? "持续 " + Math.max(0,Math.round((end-start)/60))+" 分钟" : "";
      const object=(inc.asset_id || "外部任务")+(inc.object_id ? " / "+inc.object_id : "");
      let title=zh(inc.title || "事件").replace(/TargetDown/g,"服务不可达").replace(/NodeHostDown/g,"主机不可达");
      const colon=title.indexOf(": "); if(colon>=0) title=title.slice(colon+2);
      body.appendChild(el("tr",{},[
        el("td",{},[el("strong",{text:title})]), el("td",{text:object}),
        el("td",{},[badge(result.recoverLabel,result.recoverCls)]),
        el("td",{text:inc.status!=="open" ? "已结束" : inc.need_human ? "需要人工" : zh(inc.stage || "pending")}),
        el("td",{},[el("div",{text:fmtTime(start)}),el("div",{class:"muted small",text:duration})]),
        el("td",{},[el("button",{class:"btn small",text:"查看详情",onclick:()=>openIncidentDetail(inc.id)})]),
      ]));
    });
    table.appendChild(body); root.appendChild(el("div",{class:"table-scroll"},[table]));
  }
  const total=res.total ?? list.length;
  root.appendChild(el("div",{class:"list-toolbar"},[
    el("span",{class:"muted small",text:`共 ${total} 条`}),
    el("button",{class:"btn small",text:"上一页",disabled:view.offset===0,onclick:()=>{view.offset=Math.max(0,view.offset-view.limit);renderIncidents();}}),
    el("button",{class:"btn small",text:"下一页",disabled:view.offset+list.length>=total,onclick:()=>{view.offset+=view.limit;renderIncidents();}}),
  ]));
  if(state.focus) openIncidentDetail(state.focus);
}

async function openIncidentDetail(incId) {
  setTabHash("incidents", incId);
  const d = await api("/api/incidents/" + incId);
  if (!d.ok) return;
  const inc = d.incident || {};
  const sum = d.summary || {};
  const disp = d.disposition || {};
  const body = el("div");

  // 标题
  body.appendChild(el("h2", { text: sum.title || inc.title || "" }));
  body.appendChild(el("p", {
    class: "muted small",
    text: `状态: ${sum.status_zh || ""} · 阶段: ${sum.stage_zh || ""}`
      + ((inc.generation || 1) > 1
        ? ` · 首次 ${fmtTime(inc.created_at)} · 本次复发 ${fmtTime(inc.occurrence_started_at || inc.created_at)}`
        : ` · 发现 ${fmtTime(inc.created_at)}`)
      + (inc.resolved_at ? ` · 解决 ${fmtTime(inc.resolved_at)}` : ""),
  }));

  // 为什么需要人工
  if (sum.why_human) {
    const box = el("div", {
      style: "background:rgba(229,192,123,.12);border-radius:8px;padding:12px;margin:12px 0",
    });
    box.appendChild(el("div", { text: "为什么需要你", style: "font-weight:600;margin-bottom:4px" }));
    box.appendChild(el("div", { text: sum.why_human }));
    if (sum.suggestion) box.appendChild(el("div", { class: "muted small", text: sum.suggestion, style: "margin-top:6px" }));
    body.appendChild(box);
  } else if (sum.suggestion) {
    body.appendChild(el("p", { class: "muted small", text: sum.suggestion }));
  }

  // 处置上下文（P1-01：证据 / 理由 / 权限 / 验证 / 批准拒绝）
  if (sum.automation_wait) {
    body.appendChild(el("p", {
      class: "muted small",
      text: `自动处置暂缓: ${sum.automation_wait.reason}`
        + (sum.automation_wait.retry_at ? ` · 下次自动检查: ${fmtTime(sum.automation_wait.retry_at)}` : ""),
    }));
  }
  if ((disp.proposals || []).length || disp.evidence_summary || disp.authority) {
    body.appendChild(el("h3", { text: "历史处置上下文（只读）", style: "margin:16px 0 8px;font-size:14px" }));
    if (disp.evidence_summary) {
      const evBox = el("div", {
        style: "background:rgba(120,160,255,.08);border-radius:8px;padding:10px;margin:8px 0",
      });
      evBox.appendChild(el("div", { text: "调查证据摘要", style: "font-weight:600;margin-bottom:4px" }));
      evBox.appendChild(el("div", { class: "muted small", text: disp.evidence_summary }));
      body.appendChild(evBox);
    }
    (disp.proposals || []).forEach((p) => {
      const box = el("div", {
        style: "border:1px solid var(--line);border-radius:8px;padding:12px;margin:10px 0",
      });
      box.appendChild(el("div", {
        text: `${p.capability_zh || p.capability} · ${p.asset_id}/${p.object_id}`,
        style: "font-weight:600",
      }));
      [
        `理由: ${p.reason || "-"}`,
        `runbook/template: ${p.runbook_id || p.template_id || "-"}${p.runbook_rev ? " rev " + p.runbook_rev : ""}`,
        `权限结论: ${p.readable || p.decision || "-"}${p.decision_reason ? " · " + p.decision_reason : ""}`,
        `验证目标: ${p.verification_target || "按 profile 独立判定"}`,
        `模式: ${p.mode || "manual"} · 提案 ${p.action_id}`,
        p.approval_deadline ? `批准期限: ${fmtTime(p.approval_deadline)}` : "",
      ].filter(Boolean).forEach((t) => box.appendChild(el("div", { class: "muted small", text: t })));
      body.appendChild(box);
    });
    if (disp.authority && disp.authority.ssh_account_group) {
      const authority = disp.authority;
      body.appendChild(el("div", {
        class: "muted small", text: `当前 Agent 会话账号组：${authority.ssh_account_group}`
          + (authority.ssh_account_group_source === "global" ? "（跟随默认）" : "")
          + (authority.lifecycle_block ? " · 当前已暂停或正在关闭，不能修改" : ""),
        style: "margin:6px 0",
      }));
    }
  }

  // 故障闭环：问题 → 处置 → 验证 → 恢复
  const loop = loopOutcome(inc);
  body.appendChild(el("h3", { text: "故障闭环", style: "margin:16px 0 8px;font-size:14px" }));
  body.appendChild(renderLoopSteps(loop, inc));

  // 关联操作（含验证）
  const relatedActions = inc.actions || [];
  if (relatedActions.length) {
    body.appendChild(el("h3", { text: "历史结构化操作（只读）", style: "margin:16px 0 8px;font-size:14px" }));
    relatedActions.forEach((a) => {
      const st = a.state;
      const cls = st === "success" ? "ok" : st === "failure" || st === "unknown" ? "bad" : "warn";
      const cap = ZH_CAP && ZH_CAP[a.capability] || a.capability;
      const vers = a.verifications || [];
      const vtxt = vers.length
        ? vers.map((v) => `验证 ${zh(v.status)}${v.note ? " · " + v.note : ""}`).join("；")
        : "";
      const row = el("div", {
        style: "padding:8px 0;border-bottom:1px solid var(--line);cursor:pointer",
        onclick: () => openActionDetail(a),
      }, [
        el("div", {
          style: "display:flex;justify-content:space-between;align-items:center;gap:8px",
        }, [
          el("div", {}, [
            el("div", { text: `${cap} · ${a.object_id || ""}`, style: "font-size:13px" }),
            el("div", {
              class: "muted small",
              text: `${a.id} · ${a.reason || ""}${vtxt ? " · " + vtxt : ""}`,
            }),
          ]),
          badge(zh(st), cls),
        ]),
      ]);
      body.appendChild(row);
    });
  }

  // 时间线
  if ((sum.timeline || []).length) {
    body.appendChild(el("h3", { text: "时间线", style: "margin:16px 0 8px;font-size:14px" }));
    (sum.timeline || []).forEach((t) => {
      body.appendChild(el("div", {
        class: "muted small",
        text: `${fmtTime(t.time)}  ${t.label}`,
        style: "padding:3px 0",
      }));
    });
  }

  // 操作按钮
  const actions = el("div", { class: "row-actions", style: "margin-top:16px" });
  if (inc.status === "open" && inc.need_human) {
    actions.appendChild(el("button", {
      class: "btn primary", text: "恢复自治",
      onclick: async () => {
        if (!confirm("确认人工处理完成后恢复自治？将重置本轮失败计数并重新调查规划，历史审计保留。")) return;
        const r = await api(`/api/incidents/${incId}/resume`, { method: "POST", body: JSON.stringify({}) });
        if (!r || !r.ok) { alert((r && (r.message || r.error)) || "恢复失败"); return; }
        $("modal").classList.add("hidden");
        refreshTab();
      },
    }));
  }
  if (inc.status === "open" || inc.status === "resolved") {
    actions.appendChild(el("button", {
      class: "btn danger", text: "手动关闭",
      onclick: async () => {
        const reason = prompt("关闭原因:", "问题已解决");
        if (!reason) return;
        await api(`/api/incidents/${incId}/close`, { method: "POST", body: JSON.stringify({ reason }) });
        $("modal").classList.add("hidden");
        refreshTab();
      },
    }));
  }
  actions.appendChild(el("button", {
    class: "btn", text: "原始数据",
    onclick: () => {
      $("modal-body").innerHTML = "";
      $("modal-body").appendChild(el("pre", { text: JSON.stringify(inc, null, 2) }));
      $("modal-body").appendChild(el("div", { class: "modal-actions" }, [
        el("button", { class: "btn", text: "关闭", onclick: () => $("modal").classList.add("hidden") }),
      ]));
    },
  }));
  body.appendChild(actions);

  showModal("", [body]);
  $("modal-title").textContent = "事件详情";
}

function openActionDetail(a) {
  const kids = [
    el("p", {
      class: "muted small",
      text: `${a.asset_id}/${a.object_id} · ${ZH_CAP[a.capability] || a.capability} · ${zh(a.state)}`,
    }),
  ];
  if (a.reason) kids.push(el("p", { class: "muted small", text: a.reason }));
  const vers = a.verifications || [];
  if (vers.length) {
    kids.push(el("h3", { text: "验证", style: "font-size:13px;margin:10px 0 4px" }));
    vers.forEach((v) => {
      kids.push(el("div", {
        class: "muted small",
        text: `${fmtTime(v.started_at)} · ${zh(v.status)}${v.note ? " · " + v.note : ""}`,
      }));
    });
  }
  if (a.incident_id) {
    kids.push(el("p", {
      class: "muted small",
      text: `关联事件 ${a.incident_id}`,
      style: "margin-top:8px",
    }));
  }
  kids.push(el("pre", { text: JSON.stringify(a, null, 2), style: "margin-top:10px;max-height:280px;overflow:auto" }));
  showModal(a.id, kids);
}

function confirmFormAction(title, summary, action, verifySnapshot) {
  const errorBox = el("p", { class: "error small" });
  const confirmButton = el("button", {
    type: "button", class: "btn primary", text: "确认并保存",
    onclick: async () => {
      if (confirmButton.disabled) return;
      if (verifySnapshot && !verifySnapshot()) {
        errorBox.textContent = "表单已修改，请关闭确认框并重新提交，以核对最新配置。";
        confirmButton.disabled = true;
        return;
      }
      confirmButton.disabled = true;
      try {
        const result = await action();
        if (!result.ok) {
          errorBox.textContent = humanFormError(result, "未能保存，请核对配置后重试。");
          confirmButton.disabled = false;
        } else {
          $("modal").classList.add("hidden");
        }
      } catch (_) {
        errorBox.textContent = "网络异常，未能确认保存结果。请刷新列表核对后再试。";
        confirmButton.disabled = false;
      }
    },
  });
  showModal(title, [
    ...summary.map((text) => el("p", { text })),
    errorBox,
    el("div", { class: "form-row" }, [
      el("button", { type: "button", class: "btn", text: "取消", onclick: () => $("modal").classList.add("hidden") }),
      confirmButton,
    ]),
  ]);
}

on("kb-search", "click", () => {
  setTabHash("knowledge", "");
  renderKnowledge();
});

function openKnowledgeDoc(id) {
  // pushState 保留历史，浏览器/按钮可回退
  history.pushState(null, "", "#knowledge/" + id);
  state.tab = "knowledge";
  state.focus = id;
  renderKnowledge();
}

async function renderKnowledge() {
  const root = $("knowledge-list");
  if (!root) return;
  root.innerHTML = "";
  const filters = document.querySelector("#tab-knowledge > .card");
  const docId = state.focus || "";
  if (filters) filters.classList.toggle("hidden", !!docId);
  if (docId) {
    await renderKnowledgeDoc(docId, root);
    return;
  }
  await renderKnowledgeList(root);
}

async function renderKnowledgeList(root) {
  const q = ($("kb-q") && $("kb-q").value) || "";
  const typ = ($("kb-type") && $("kb-type").value) || "";
  const st = ($("kb-status") && $("kb-status").value) || "";
  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (typ) params.set("type", typ);
  if (st) params.set("status", st);
  const res = await api("/api/knowledge?" + params.toString());
  if (!res.ok) {
    root.appendChild(el("div", { class: "card muted", text: "加载失败" }));
    return;
  }
  const list = res.knowledge || [];
  if (!list.length) {
    root.appendChild(emptyState("无匹配知识", "换个关键词或调整类型/状态筛选试试。"));
    return;
  }
  list.forEach((k) => {
    const card = el("div", { class: "card kb-list-item" });
    card.onclick = () => openKnowledgeDoc(k.id);
    card.appendChild(el("h2", { text: k.title, style: "font-size:15px;margin-bottom:6px" }));
    const meta = el("div", { class: "muted small", style: "display:flex;gap:10px;flex-wrap:wrap;align-items:center" });
    const typeLabel = { issue: "问题", procedure: "流程", system: "系统", reference: "参考" };
    const statusLabel = { active: "生效", deprecated: "已弃用", invalid: "未生效", draft: "草稿" };
    meta.appendChild(badge(typeLabel[k.type] || k.type, k.type === "issue" ? "warn" : k.type === "procedure" ? "dim" : "ok"));
    meta.appendChild(badge(statusLabel[k.status] || k.status, k.status === "active" ? "ok" : k.status === "deprecated" ? "bad" : "dim"));
    meta.appendChild(el("span", { text: "id: " + k.id }));
    card.appendChild(meta);
    if ((k.objects || []).length) {
      card.appendChild(el("div", {
        class: "muted small",
        text: "涉及: " + k.objects.join(" · "),
        style: "margin-top:6px",
      }));
    }
    if ((k.tags || []).length) {
      card.appendChild(el("div", { class: "muted small", text: "标签: " + k.tags.join(" · ") }));
    }
    card.appendChild(el("div", { class: "row-actions", style: "margin-top:10px" }, [
      el("button", { class: "btn small", text: "阅读文档", onclick: (e) => { e.stopPropagation(); openKnowledgeDoc(k.id); } }),
    ]));
    root.appendChild(card);
  });
}

async function renderKnowledgeDoc(docId, root) {
  const res = await api("/api/knowledge?id=" + encodeURIComponent(docId));
  if (!res.ok) {
    root.appendChild(el("div", { class: "card muted", text: "未找到文档" }));
    return;
  }
  const k = res.knowledge;
  const layout = el("div", { class: "kb-layout" });

  // 侧栏：返回 + 本页目录 + 全部文档
  const side = el("div", { class: "kb-side" });
  side.appendChild(el("div", {
    class: "side-title",
  }, [
    el("a", {
      text: "← 全部知识",
      onclick: () => {
        history.pushState(null, "", "#knowledge");
        state.focus = "";
        renderKnowledge();
      },
      style: "font-weight:600",
    }),
  ]));
  const toc = collectToc(k.body || "");
  if (toc.length) {
    side.appendChild(el("div", { class: "side-title", text: "本页目录" }));
    toc.forEach((t) => {
      side.appendChild(el("a", {
        text: t.text,
        class: t.level === 1 ? "" : t.level === 2 ? "l2" : "l3",
        onclick: () => {
          const n = document.getElementById(t.id);
          if (n) n.scrollIntoView({ behavior: "smooth", block: "start" });
        },
      }));
    });
  }

  // 主栏：文档正文
  const main = el("div", { class: "kb-main" });
  main.appendChild(el("div", { class: "crumb" }, [
    el("a", {
      text: "知识库",
      onclick: () => {
        history.pushState(null, "", "#knowledge");
        state.focus = "";
        renderKnowledge();
      },
    }),
    document.createTextNode(" / " + (k.title || k.id)),
  ]));
  main.appendChild(el("h1", { class: "doc-title", text: k.title || k.id }));
  const meta = el("div", { class: "doc-meta" });
  meta.appendChild(badge(k.type, k.type === "issue" ? "warn" : k.type === "procedure" ? "dim" : "ok"));
  meta.appendChild(badge(k.status, k.status === "active" ? "ok" : k.status === "deprecated" ? "bad" : "dim"));
  meta.appendChild(el("span", { class: "muted small", text: "id: " + k.id }));
  if ((k.objects || []).length) {
    meta.appendChild(el("span", { class: "muted small", text: "涉及: " + k.objects.join(" · ") }));
  }
  if ((k.tags || []).length) {
    meta.appendChild(el("span", { class: "muted small", text: "标签: " + k.tags.join(" · ") }));
  }
  main.appendChild(meta);
  main.appendChild(renderMarkdown(k.body || ""));

  layout.appendChild(side);
  layout.appendChild(main);
  root.appendChild(layout);
}

async function renderAudit() {
  const root = $("audit-list");
  root.innerHTML = "";

  // 筛选栏
  const bar = el("div", { class: "card" });
  bar.appendChild(el("h2", { text: "审计日志" }));
  const row = el("div", { class: "form-row" });
  const kw = el("input", { id: "audit-kw", placeholder: "搜索关键词…" });
  const from = el("input", { id: "audit-from", type: "datetime-local" });
  const to = el("input", { id: "audit-to", type: "datetime-local" });
  const btn = el("button", { class: "btn primary", text: "搜索", onclick: () => doSearch() });
  const btnReset = el("button", { class: "btn", text: "重置", onclick: () => {
    kw.value = ""; from.value = ""; to.value = ""; doSearch();
  }});
  row.appendChild(el("label", { text: "关键词" }, [kw]));
  row.appendChild(el("label", { text: "开始" }, [from]));
  row.appendChild(el("label", { text: "结束" }, [to]));
  row.appendChild(btn);
  row.appendChild(btnReset);
  bar.appendChild(row);
  root.appendChild(bar);

  const resultDiv = el("div");
  root.appendChild(resultDiv);

  async function doSearch() {
    const params = new URLSearchParams();
    if (kw.value) params.set("q", kw.value);
    if (from.value) params.set("from", String(new Date(from.value).getTime() / 1000));
    if (to.value) params.set("to", String(new Date(to.value).getTime() / 1000));
    params.set("limit", "200");
    const res = await api(`/api/audit?${params}`);
    resultDiv.innerHTML = "";
    if (!res.ok) return;
    const list = res.audit || [];
    if (!list.length) {
      resultDiv.appendChild(emptyState("无匹配记录", "调整筛选条件或时间范围后重试。"));
      return;
    }
    const detailText = (a) => {
      try {
        const d = JSON.parse(a.detail_json || "{}");
        return Object.entries(d).map(([k, v]) => `${k}=${v}`).join(" ");
      } catch { return ""; }
    };
    const pageSize = 50;
    const pages = Math.max(1, Math.ceil(list.length / pageSize));
    let page = 0;
    const renderPage = () => {
      resultDiv.innerHTML = "";
      const meta = el("div", {
        class: "muted small",
        style: "margin:10px 2px 8px;display:flex;gap:12px;align-items:center;flex-wrap:wrap",
      }, [el("span", { text: `共 ${list.length} 条${list.length >= 200 ? "（最多返回 200 条，可缩小时间范围）" : ""}` })]);
      const pager = el("div", { style: "display:flex;gap:8px;align-items:center;margin-left:auto" });
      const prev = el("button", {
        class: "btn small", text: "上一页", onclick: () => { if (page > 0) { page -= 1; renderPage(); } },
      });
      const next = el("button", {
        class: "btn small", text: "下一页", onclick: () => { if (page < pages - 1) { page += 1; renderPage(); } },
      });
      if (page <= 0) prev.disabled = true;
      if (page >= pages - 1) next.disabled = true;
      pager.appendChild(prev);
      pager.appendChild(el("span", { class: "muted small", text: `${page + 1} / ${pages}` }));
      pager.appendChild(next);
      meta.appendChild(pager);
      resultDiv.appendChild(meta);

      const table = el("table", { class: "audit-table" });
      table.appendChild(el("tr", {}, [
        el("th", { text: "时间" }), el("th", { text: "主体" }), el("th", { text: "条目" }), el("th", { text: "资产/对象" }), el("th", { text: "详情" }),
      ]));
      list.slice(page * pageSize, (page + 1) * pageSize).forEach((a) => {
        const detail = detailText(a);
        const detailCell = el("td", { class: "muted small audit-detail", text: detail, title: detail });
        const row = el("tr", {
          style: "cursor:pointer",
          onclick: () => showModal("审计详情 · " + (a.entry || ""), [
            el("div", { class: "form-col" }, [
              el("p", { class: "muted small", text: `${fmtTime(a.at)} · ${a.actor_type}:${a.actor_id} · ${(a.asset_id || "-") + "/" + (a.object_id || "-")}` }),
              el("pre", { class: "audit-detail-full", text: detail || "（无详情）" }),
            ]),
          ]),
        }, [
          el("td", { text: fmtTime(a.at), style: "white-space:nowrap" }),
          el("td", { text: a.actor_type + ":" + a.actor_id }),
          el("td", { text: a.entry }),
          el("td", { text: (a.asset_id || "-") + "/" + (a.object_id || "-"), style: "white-space:nowrap" }),
          detailCell,
        ]);
        table.appendChild(row);
      });
      resultDiv.appendChild(table);
    };
    renderPage();
  }
  doSearch();
}

/* ---- SSH connections / credentials ---- */
function credLabel(c) {
  return `${c.id.slice(0, 12)} · ${c.kind} · ${c.name || "(未命名)"}`;
}

function hostStatusBadge(ep) {
  if (!ep) return el("span", { class: "badge dim", text: "未配置 SSH" });
  const trusted = !!ep.host_key_trusted_at && !!ep.host_key_sha256;
  return el("span", {
    class: "badge " + (trusted ? "ok" : "warn"),
    text: trusted ? "SSH 已信任" : "SSH 待信任",
  });
}

async function testHostChannel(assetId, role) {
  const out = await api(`/api/assets/${assetId}/test`, {
    method: "POST",
    body: JSON.stringify(role ? { role } : {}),
  });
  return showChannelResult(assetId, out, role);
}

function showChannelResult(assetId, out, role) {
  role = out.account_group || role;
  const ch = out.channel === "ssh" ? "原生 SSH" : "无通道";
  const kids = [];

  if (out.detail === "host_key_untrusted" && out.host_key_info) {
    const info = out.host_key_info;
    kids.push(el("p", {
      text: "首次连接，需要确认主机指纹",
      style: "font-size:16px;font-weight:600",
    }));
    kids.push(el("p", {
      class: "muted",
      text: `主机 ${info.host}:${info.port}　算法 ${info.key_type || "unknown"}`,
    }));
    kids.push(el("p", {
      style: "font-family:ui-monospace,Menlo,monospace;font-size:13px;margin:12px 0;padding:10px;background:rgba(255,255,255,.05);border-radius:8px",
      text: info.fingerprint || "(无法获取指纹)",
    }));
    kids.push(el("p", {
      class: "muted small",
      text: "请与服务器上的指纹核对（ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub）。",
    }));
    showModal(`信任主机 · ${assetId}`, kids);
    // 追加按钮到 modal actions
    const actions = document.querySelector(".modal-actions");
    actions.querySelectorAll(".btn-trust").forEach((b) => b.remove());
    const cancel = el("button", {
      class: "btn btn-trust", text: "取消",
      onclick: () => {
        $("modal").classList.add("hidden");
        actions.querySelectorAll(".btn-trust").forEach((b) => b.remove());
      },
    });
    const trust = el("button", {
      class: "btn primary btn-trust", text: "信任并连接",
      onclick: async () => {
        trust.disabled = true;
        trust.textContent = "信任中…";
        const t = await api("/api/ssh/endpoints/trust", {
          method: "POST",
          body: JSON.stringify({
            asset_id: assetId,
            ...(role ? { role } : {}),
            host_key_sha256: info.fingerprint,
            host_key_line: info.key_line || "",
          }),
        });
        if (!t.ok) {
          trust.textContent = "信任失败";
          trust.disabled = false;
          kids.push(el("p", { class: "error", text: t.error || "trust failed" }));
          return;
        }
        trust.textContent = "已信任，继续连接…";
        const again = await api(`/api/assets/${assetId}/test`, {
          method: "POST",
          body: JSON.stringify(role ? { role } : {}),
        });
        actions.querySelectorAll(".btn-trust").forEach((b) => b.remove());
        showChannelResult(assetId, again, role);
        renderConnections();
      },
    });
    actions.insertBefore(trust, actions.firstChild);
    actions.insertBefore(cancel, trust.nextSibling);
    return out;
  }

  if (out.detail === "host_key_changed") {
    const info = out.host_key_info || {};
    kids.push(el("p", {
      text: "主机密钥已变更，已阻止连接",
      style: "font-size:16px;font-weight:600;color:var(--bad)",
    }));
    kids.push(el("p", {
      class: "muted",
      text: `${info.host || assetId}:${info.port || ""} 的指纹与之前记录不一致，不会自动覆盖。`,
    }));
    kids.push(el("p", { class: "small", text: "已保存的指纹：" }));
    kids.push(el("p", {
      style: "font-family:ui-monospace,Menlo,monospace;font-size:12px;color:var(--warn)",
      text: info.stored_fingerprint || "-",
    }));
    kids.push(el("p", { class: "small", text: "当前指纹：" }));
    kids.push(el("p", {
      style: "font-family:ui-monospace,Menlo,monospace;font-size:12px;color:var(--bad)",
      text: info.current_fingerprint || "-",
    }));
    kids.push(el("p", {
      class: "muted small",
      text: "若确认服务器重装/更换，请在服务器核对指纹后再手动选择信任新指纹。",
    }));
    showModal(`安全警告 · ${assetId}`, kids);
    const actions = document.querySelector(".modal-actions");
    actions.querySelectorAll(".btn-trust").forEach((b) => b.remove());
    const retrust = el("button", {
      class: "btn danger btn-trust", text: "确认换机，信任新指纹",
      onclick: async () => {
        if (!confirm("确认服务器身份无误？将用新指纹覆盖旧记录。")) return;
        const scan = out.host_key_scan || {};
        const t = await api("/api/ssh/endpoints/trust", {
          method: "POST",
          body: JSON.stringify({
            asset_id: assetId,
            ...(role ? { role } : {}),
            host_key_sha256: info.current_fingerprint || scan.fingerprint,
            host_key_line: scan.key_line || "",
          }),
        });
        actions.querySelectorAll(".btn-trust").forEach((b) => b.remove());
        if (!t.ok) {
          kids.push(el("p", { class: "error", text: t.error || "trust failed" }));
          return;
        }
        const again = await api(`/api/assets/${assetId}/test`, {
          method: "POST",
          body: JSON.stringify(role ? { role } : {}),
        });
        showChannelResult(assetId, again, role);
        renderConnections();
      },
    });
    actions.insertBefore(retrust, actions.firstChild);
    return out;
  }

  // 常规结果
  const verdict = out.ok ? "通" : "不通";
  const color = out.ok ? "var(--ok)" : "var(--bad)";
  kids.push(el("p", {
    text: `结果：${ch} ${verdict}`,
    style: `font-size:16px;font-weight:600;color:${color}`,
  }));
  kids.push(el("p", { text: out.hint || "", class: "muted" }));
  if (out.has_credential !== undefined) {
    const authText = out.auth_method === "key" ? "密钥登录"
      : out.auth_method === "password" ? "密码登录"
      : out.has_credential ? "已绑定凭据" : "未配置密码或密钥";
    kids.push(el("p", { class: "small", text: `当前认证方式：${authText}` }));
  }
  const statusMap = {
    ssh_ok: "SSH 认证与连接正常",
    ssh_failed: "SSH 连接或认证失败",
    ssh_error: "SSH 测试出现异常",
    endpoint_without_credential: "未配置密码或密钥",
    host_key_untrusted: "主机指纹尚未信任",
    host_key_changed: "主机密钥变更",
    ssh_not_configured: "未配置 SSH",
    none: "没有可用通道",
  };
  kids.push(el("p", {
    class: "small muted",
    text: `状态：${statusMap[out.detail] || out.detail || "-"}`,
  }));
  if (out.probe_cmds && out.probe_cmds.length) {
    out.probe_cmds.forEach((r) => {
      kids.push(el("p", {
        class: "small",
        text: `${r.ok ? "✓" : "✗"} ${r.cmd} → ${r.stdout || r.stderr || r.returncode}`,
      }));
    });
  }
  if (out.raw && out.raw.output) {
    kids.push(el("details", {}, [
      el("summary", { class: "small muted", text: "技术细节" }),
      el("pre", {
        class: "small",
        style: "white-space:pre-wrap;color:var(--dim)",
        text: ellipsize(out.raw.output, 400),
      }),
    ]));
  }
  showModal(`连接测试 · ${assetId}`, kids);
  return out;
}

/* ---- 连接资源管理器：列表 + 详情抽屉 ---- */
function openDrawer(title, contentNodes) {
  $("drawer-title").textContent = title;
  const body = $("drawer-body");
  body.innerHTML = "";
  (contentNodes || []).forEach((n) => body.appendChild(n));
  $("drawer").classList.remove("hidden");
}
function restoreConnForm() {
  const stash = $("conn-form-stash");
  if (restoreConnForm.current && stash) stash.appendChild(restoreConnForm.current);
  restoreConnForm.current = null;
}
function closeDrawer() {
  restoreConnForm();
  $("drawer").classList.add("hidden");
  const body = $("drawer-body");
  if (body) body.innerHTML = "";
}
function openDrawerForm(title, formId, beforeNodes = []) {
  const form = $(formId);
  restoreConnForm();
  const kids = [...beforeNodes];
  if (form) { kids.push(form); restoreConnForm.current = form; }
  openDrawer(title, kids);
}
on("drawer-close", "click", closeDrawer);
on("drawer-scrim", "click", closeDrawer);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && $("drawer") && !$("drawer").classList.contains("hidden")) {
    if (!$("modal").classList.contains("hidden")) return;
    e.preventDefault();
    closeDrawer();
  }
});

function detailRow(key, val) {
  return el("div", { class: "detail-row" }, [
    el("span", { class: "detail-key", text: key }),
    typeof val === "string" ? el("span", { class: "detail-val", text: val }) : el("span", { class: "detail-val" }, [val]),
  ]);
}
function detailRows(pairs) {
  const box = el("div", { class: "detail-rows" });
  pairs.forEach(([k, v]) => box.appendChild(detailRow(k, v)));
  return box;
}

/** 三态语义：配置启用 / SSH 信任 / 最近测试（会话内结果），互不混用 */
function connStateBadges(a, ep, testResult) {
  const nodes = [];
  nodes.push(badge(a.enabled ? "已启用" : "已停用", a.enabled ? "ok" : "dim"));
  const trusted = !!(ep && ep.host_key_trusted_at && ep.host_key_sha256);
  nodes.push(badge(ep ? (trusted ? "SSH 已信任" : "SSH 待信任") : "未配置 SSH", ep ? (trusted ? "ok" : "warn") : "dim"));
  if (testResult) nodes.push(badge(testResult.ok ? "连接成功" : "连接失败", testResult.ok ? "ok" : "bad"));
  return nodes;
}

function renderAccountGroups(groupRes, { hosts, creds, roles, view }) {
  const box = $("account-groups-list");
  if (!box) return;
  if (groupRes && groupRes.ok) view.groupsSnapshot = groupRes.groups || [];
  const groups = view.groupsSnapshot || [];
  if (!groupRes || !groupRes.ok) return;
  box.innerHTML = "";
  if (!groups.length) {
    box.appendChild(emptyState("还没有账号组", "新建账号组后，可把主机账号挂进组，供 Agent 与会话选择。", el("button", {
      class: "btn primary", type: "button", text: "+ 新建账号组",
      onclick: () => openDrawerForm("新建账号组", "account-group-create"),
    })));
    return;
  }
  groups.forEach((g) => {
    const members = g.members || [];
    const card = el("div", { class: "group-card" });
    const head = el("button", {
      class: "group-head", type: "button",
      onclick: () => openGroupDetail(g, { hosts, creds }),
    }, [
      el("span", { class: "group-head-name", text: g.label || g.name }),
      el("code", { class: "small muted", text: g.name }),
      el("span", { class: "group-head-count", text: `${members.length} 个账号` }),
      el("span", { style: "margin-left:auto;display:flex;gap:8px;align-items:center" }, [
        el("button", {
          type: "button", class: "btn small", text: "添加账号",
          onclick: (ev) => {
            ev.stopPropagation();
            openGroupDetail(g, { hosts, creds, focusAssign: true });
          },
        }),
        el("button", {
          type: "button", class: "btn small danger", text: "删除",
          onclick: async (ev) => {
            ev.stopPropagation();
            const impact = members.length
              ? `组下 ${members.length} 个账号将被解绑（主机与凭据保留）。`
              : "该组当前没有账号。";
            if (!window.confirm(`删除账号组「${g.label || g.name}」？\n${impact}`)) return;
            const r = await api("/api/ssh/account-groups?name=" + encodeURIComponent(g.name), { method: "DELETE" });
            if (!r.ok) showModal("删除失败", [el("pre", { text: r.message || r.error || "" })]);
            renderConnections();
          },
        }),
      ]),
    ]);
    card.appendChild(head);
    const table = el("table", { class: "group-members" });
    table.appendChild(el("tr", {}, [
      el("th", { text: "主机 / 账号" }), el("th", { text: "凭据" }), el("th", { text: "操作" }),
    ]));
    members.slice(0, 6).forEach((m) => {
      const cred = m.credential && m.credential.name ? m.credential.name : (m.credential_id ? "已绑定" : "沿用账号");
      table.appendChild(el("tr", {}, [
        el("td", {}, [
          el("div", { text: m.asset_id || "-", style: "font-weight:600" }),
          el("div", { class: "muted small", text: `${m.username || "?"}@${m.host || "?"}:${m.port || 22}` }),
        ]),
        el("td", { class: "muted small", text: cred }),
        el("td", { class: "ops" }, [
          el("button", {
            type: "button", class: "btn small", text: "移出",
            onclick: async () => {
              const r = await api("/api/ssh/account-groups/member", {
                method: "DELETE",
                body: JSON.stringify({ asset_id: m.asset_id, group: g.name }),
              });
              if (!r.ok) showModal("移出失败", [el("pre", { text: r.message || r.error || "" })]);
              renderConnections();
            },
          }),
        ]),
      ]));
    });
    if (members.length > 6) {
      table.appendChild(el("tr", {}, [el("td", {
        colspan: "3", class: "muted small",
        text: `另有 ${members.length - 6} 个账号，点卡片进入详情查看全部。`,
      })]));
    }
    if (!members.length) {
      table.appendChild(el("tr", {}, [el("td", {
        colspan: "3", class: "muted small", text: "还没有挂账号。",
      })]));
    }
    card.appendChild(table);
    box.appendChild(card);
  });
}

function syncConnFormSelects({ hosts, creds, roles, groups }) {
  const keep = (id, options) => {
    const input = $(id), value = input && input.value;
    fillSelect(id, options);
    if (input && options.some((o) => o.v === value)) input.value = value;
  };
  keep("host-cred", [{ v: "", t: "（无）" }, ...creds.map((c) => ({ v: c.id, t: credLabel(c) }))]);
  keep("host-role", roles.map((r) => ({ v: r.name, t: `${r.name} · ${r.label || r.kind || ""}` })));
  keep("ssh-test-asset", hosts.map((a) => ({ v: a.id, t: a.id + " / " + (a.display_name || "") })));
  keep("ssh-test-role", roles.map((r) => ({ v: r.name, t: `${r.label || r.name}` })));
  keep("ag-assign-group", groups.map((g) => ({ v: g.name, t: `${g.label || g.name} (${g.name})` })));
  const assigned = new Set();
  groups.forEach((g) => (g.members || []).forEach((m) => assigned.add(g.name + "\0" + m.asset_id)));
  const currentGroup = $("ag-assign-group") && $("ag-assign-group").value;
  keep("ag-assign-asset", hosts.map((a) => {
    const taken = currentGroup && assigned.has(currentGroup + "\0" + a.id);
    return { v: a.id, t: `${a.id} / ${a.display_name || ""}` + (taken ? "（已在此组）" : ""), disabled: taken };
  }));
  keep("ag-assign-cred", [{ v: "", t: "沿用已有账号凭据" }, ...creds.map((c) => ({ v: c.id, t: credLabel(c) }))]);
}

function openGroupDetail(g, { hosts, creds, focusAssign = false } = {}) {
  const members = g.members || [];
  const kids = [detailRows([
    ["组名", g.name],
    ["显示名", g.label || g.name],
    ["描述", g.description || "—"],
    ["账号数", String(members.length)],
  ])];
  if (members.length) {
    const table = el("table", { class: "group-members" });
    table.appendChild(el("tr", {}, [
      el("th", { text: "主机 / 账号" }), el("th", { text: "凭据" }), el("th", { text: "操作" }),
    ]));
    members.forEach((m) => {
      const cred = m.credential && m.credential.name ? m.credential.name : (m.credential_id ? "已绑定" : "沿用账号");
      table.appendChild(el("tr", {}, [
        el("td", {}, [
          el("div", { text: m.asset_id || "-", style: "font-weight:600" }),
          el("div", { class: "muted small", text: `${m.username || "?"}@${m.host || "?"}:${m.port || 22}` }),
        ]),
        el("td", { class: "muted small", text: cred }),
        el("td", { class: "ops" }, [
          el("button", {
            type: "button", class: "btn small", text: "移出",
            onclick: async () => {
              const r = await api("/api/ssh/account-groups/member", {
                method: "DELETE",
                body: JSON.stringify({ asset_id: m.asset_id, group: g.name }),
              });
              if (!r.ok) showModal("移出失败", [el("pre", { text: r.message || r.error || "" })]);
              closeDrawer();
              renderConnections();
            },
          }),
        ]),
      ]));
    });
    kids.push(table);
    kids.push(el("hr", { style: "border:none;border-top:1px solid var(--line);margin:16px 0" }));
  }
  kids.push(el("h4", { text: "添加账号到此分组", style: "margin:0 0 10px;font-size:13px" }));
  const form = $("ag-assign-form");
  const groupSel = $("ag-assign-group");
  if (groupSel) groupSel.value = g.name;
  if (form) { kids.push(form); restoreConnForm.current = form; }
  openDrawer(g.label || g.name, kids);
  if (focusAssign && $("ag-assign-asset")) $("ag-assign-asset").focus();
}

function openCredDetail(c) {
  const kids = [detailRows([
    ["名称", c.name || "(未命名)"],
    ["类型", c.kind === "private_key" ? "私钥" : "密码"],
    ["ID", c.id.slice(0, 12) + "…"],
  ])];
  const actions = el("div", { class: "detail-actions" }, [
    el("button", {
      class: "btn", type: "button", text: "更新凭据",
      onclick: () => { closeDrawer(); openCredentialRotation(c); },
    }),
    el("button", {
      class: "btn", type: "button", text: "部署公钥",
      onclick: async () => {
        const hosts = (renderConnections.view && renderConnections.view.hostsSnapshot) || [];
        if (!hosts.length) { showModal("提示", [el("p", { text: "还没有主机，先添加主机再部署公钥。" })]); return; }
        const sel = el("select", {}, hosts.map((h) => el("option", { value: h.id, text: `${h.id} / ${h.display_name || ""}` })));
        showModal("部署公钥 · " + (c.name || c.id.slice(0, 10)), [
          el("div", { class: "form-col" }, [
            el("p", { class: "muted small", text: "把该密钥凭据的公钥安装到目标主机的 authorized_keys。" }),
            el("label", {}, [el("span", { text: "目标主机" }), sel]),
            el("button", {
              class: "btn primary", type: "button", text: "部署",
              onclick: async (ev) => {
                ev.target.disabled = true;
                const r = await api("/api/ssh/credentials/deploy-pubkey", { method: "POST", body: JSON.stringify({ id: c.id, asset_id: sel.value }) });
                ev.target.disabled = false;
                showModal("部署结果", [el("pre", { text: JSON.stringify(r, null, 2) })]);
              },
            }),
          ]),
        ]);
      },
    }),
  ]);
  kids.push(actions);
  openDrawer(c.name || "凭据详情", kids);
}

function openHostDetail(a) {
  const view = renderConnections.view || {};
  const eps = a.ssh_endpoints || [];
  const ep = eps.find((e) => e.role === "default") || eps[0];
  const groups = view.groupsSnapshot || [];
  const group = ep ? groups.find((g) => g.name === ep.role) : null;
  const creds = view.credentialsSnapshot || [];
  const cred = ep && ep.credential_id ? creds.find((c) => c.id === ep.credential_id) : null;
  const trusted = !!(ep && ep.host_key_trusted_at && ep.host_key_sha256);
  const testResult = (view.testResults || new Map()).get(a.id);
  const kids = [];
  kids.push(el("div", { style: "margin:0 0 14px;display:flex;gap:8px;flex-wrap:wrap" }, connStateBadges(a, ep, testResult)));
  kids.push(detailRows([
    ["连接地址", ep ? `${ep.host}:${ep.port}` : "未配置 SSH"],
    ["登录账号", ep ? (ep.username || "root") : "—"],
    ["账号组", group ? (group.label || group.name) : (ep ? ep.role : "—")],
    ["凭据", cred ? `${cred.name || cred.id.slice(0, 10)}（${cred.kind === "private_key" ? "密钥" : "密码"}）` : (ep ? "沿用已有账号凭据" : "—")],
    ["SSH 信任", ep ? (trusted ? "主机指纹已建立信任" : "首次连接需确认主机指纹") : "未配置 SSH"],
    ["最近测试", testResult ? `${testResult.ok ? "连接成功" : "连接失败"} · ${testResult.text}` : "本轮尚未测试"],
  ]));
  const actions = el("div", { class: "detail-actions" }, [
    el("button", {
      class: "btn primary", type: "button", text: "测试连接",
      onclick: async (ev) => {
        ev.target.disabled = true;
        ev.target.textContent = "测试中…";
        const out = await testHostChannel(a.id, ep ? ep.role : "default");
        if (!view.testResults) view.testResults = new Map();
        view.testResults.set(a.id, { ok: !!out.ok, text: out.hint || out.detail || (out.ok ? "通过" : "未通过") });
        closeDrawer();
        renderConnections();
        openHostDetail(a);
      },
    }),
    el("button", {
      class: "btn", type: "button", text: "编辑配置",
      onclick: () => { closeDrawer(); openHostEdit(a); },
    }),
  ]);
  if (ep) {
    actions.appendChild(el("button", {
      class: "btn", type: "button", text: "打开终端",
      onclick: () => { closeDrawer(); openTerminal(a.id, ep); },
    }));
    if (!trusted) {
      actions.appendChild(el("button", {
        class: "btn", type: "button", text: "信任 host key",
        onclick: async () => {
          const r = await api(`/api/assets/${a.id}/test`, { method: "POST", body: JSON.stringify({ role: ep.role }) });
          showChannelResult(a.id, r, ep.role);
        },
      }));
    }
    actions.appendChild(el("button", {
      class: "btn", type: "button", text: "改用密钥登录",
      onclick: async () => {
        closeDrawer();
        const go = confirm("将改用密钥登录：\n1. 生成密钥对\n2. 用当前密码部署公钥\n3. 验证密钥登录\n\n确定切换？\n（点「取消」不做任何改动）");
        if (!go) return;
        showModal("改用密钥登录", [el("p", { text: "正在处理，请稍候…" })]);
        const pre = await api(`/api/assets/${a.id}/test`, { method: "POST", body: JSON.stringify({ role: ep.role }) });
        if (pre.detail === "host_key_untrusted" || pre.detail === "host_key_changed") {
          showChannelResult(a.id, pre, ep.role);
          return;
        }
        const r = await api("/api/ssh/switch-to-key", {
          method: "POST",
          body: JSON.stringify({ asset_id: a.id, role: ep.role, delete_password: false, trust_host_key: true }),
        });
        showModal("改用密钥登录", [el("p", { text: r.hint || (r.ok ? "切换完成" : "切换未完成") }), el("pre", { text: JSON.stringify(r, null, 2) })]);
        renderConnections();
      },
    }));
  }
  actions.appendChild(el("button", {
    class: "btn", type: "button", text: a.enabled ? "停用" : "启用",
    onclick: async () => {
      const result = await api(`/api/assets/${a.id}/update`, {
        method: "POST", body: JSON.stringify({ enabled: !a.enabled }),
      }).catch(() => ({ ok: false, error: "请求失败，请稍后重试。" }));
      if (!result.ok) { showModal("操作失败", [el("p", { text: result.hint || result.error || "主机状态未保存，请重试。" })]); return; }
      closeDrawer();
      renderConnections();
    },
  }));
  actions.appendChild(el("button", {
    class: "btn danger", type: "button", text: "删除主机",
    onclick: async () => {
      if (!confirm(`删除主机 ${a.id}？会一并删除其对象与 SSH 端点。`)) return;
      const r = await api(`/api/assets/${a.id}`, { method: "DELETE" }).catch(() => ({ ok: false, error: "请求失败，请稍后重试。" }));
      if (!r.ok) { showModal("删除失败", [el("p", { text: r.hint || r.error || "主机未删除，请重试。" })]); return; }
      closeDrawer();
      renderConnections();
    },
  }));
  kids.push(actions);
  openDrawer(a.display_name || a.id, kids);
}

function openHostEdit(a) {
  const view = renderConnections.view || {};
  const eps = a.ssh_endpoints || [];
  const ep = eps.find((e) => e.role === "default") || eps[0];
  const creds = view.credentialsSnapshot || [];
  const groups = view.groupsSnapshot || [];
  const nameIn = el("input", { value: a.display_name || "", placeholder: "主机显示名称" });
  const addrIn = el("input", { value: ep ? ep.host : "", placeholder: "IP 地址或域名" });
  const portIn = el("input", { type: "number", value: ep ? ep.port : 22, min: 1, max: 65535 });
  const userIn = el("input", { value: ep ? (ep.username || "root") : "root", placeholder: "root" });
  const roleSel = el("select", {}, groups.map((g) => el("option", {
    value: g.name, text: `${g.label || g.name} (${g.name})`, ...(ep && ep.role === g.name ? { selected: true } : {}),
  })));
  const credSel = el("select", {}, [
    el("option", { value: "", text: "沿用已有账号凭据" }),
    ...creds.map((c) => el("option", { value: c.id, text: credLabel(c), ...(ep && ep.credential_id === c.id ? { selected: true } : {}) })),
  ]);
  const enabledChk = el("input", { type: "checkbox" });
  enabledChk.checked = !!a.enabled;
  const secretIn = el("input", { type: "password", placeholder: "留空则不修改认证", autocomplete: "new-password" });
  const msg = el("p", { class: "workspace-feedback", "aria-live": "polite" });
  const form = el("div", { class: "form-row workspace-form" }, [
    el("label", {}, [el("span", { text: "名称" }), nameIn]),
    el("label", {}, [el("span", { text: "地址" }), addrIn]),
    el("label", {}, [el("span", { text: "端口" }), portIn]),
    el("label", {}, [el("span", { text: "用户" }), userIn]),
    el("label", {}, [el("span", { text: "账号组" }), roleSel]),
    el("label", {}, [el("span", { text: "凭据" }), credSel]),
    el("label", {}, [el("span", { text: "新密码 / 私钥（可选）" }), secretIn]),
    el("label", { class: "chk", style: "flex-direction:row;align-items:center;gap:8px" }, [enabledChk, el("span", { text: "启用此主机" })]),
    el("div", { class: "workspace-actions workspace-field-wide" }, [
      el("button", {
        class: "btn primary", type: "button", text: "保存配置",
        onclick: async (ev) => {
          ev.target.disabled = true;
          msg.textContent = "保存中…";
          const body = {
            display_name: nameIn.value.trim(),
            host: addrIn.value.trim(),
            port: Number(portIn.value || 22),
            username: userIn.value.trim() || "root",
            role: roleSel.value,
            credential_id: credSel.value || "",
            enabled: enabledChk.checked,
          };
          if (secretIn.value.trim()) body.password = secretIn.value;
          const r = await api(`/api/assets/${a.id}/update`, { method: "POST", body: JSON.stringify(body) }).catch(() => ({ ok: false, error: "请求失败，请稍后重试。" }));
          ev.target.disabled = false;
          if (!r.ok) { msg.textContent = "保存失败：" + (r.hint || r.error || ""); msg.classList.add("error"); return; }
          msg.textContent = "已保存。";
          msg.classList.remove("error");
          renderConnections();
        },
      }),
    ]),
    msg,
  ]);
  openDrawer("编辑配置 · " + (a.display_name || a.id), [form]);
}

function renderHostList(hosts) {
  const box = $("host-list");
  const count = $("host-list-count");
  const view = renderConnections.view || {};
  const query = (($("conn-host-search") && $("conn-host-search").value) || "").trim().toLowerCase();
  const filtered = query ? hosts.filter((a) => {
    const eps = a.ssh_endpoints || [];
    const ep = eps.find((e) => e.role === "default") || eps[0];
    const hay = `${a.id} ${a.display_name || ""} ${ep ? ep.host : ""} ${ep ? ep.username : ""}`.toLowerCase();
    return hay.includes(query);
  }) : hosts;
  if (count) count.textContent = `${filtered.length}${query ? ` / ${hosts.length}` : ""} 台主机`;
  if (!box) return;
  box.innerHTML = "";
  if (!hosts.length) {
    box.appendChild(emptyState("还没有主机", "添加后可在这里管理 SSH 连接、凭据与账号组。", el("button", {
      class: "btn primary", type: "button", text: "+ 添加主机",
      onclick: () => openDrawerForm("添加主机", "host-add-form"),
    })));
    return;
  }
  if (!filtered.length) {
    box.appendChild(emptyState("没有匹配的主机", "换个关键词试试。"));
    return;
  }
  filtered.forEach((a) => {
    const eps = a.ssh_endpoints || [];
    const ep = eps.find((e) => e.role === "default") || eps[0];
    const testResult = (view.testResults || new Map()).get(a.id);
    const row = el("button", {
      class: "conn-row", type: "button",
      onclick: () => openHostDetail(a),
    }, [
      el("div", { class: "conn-row-main" }, [
        el("div", { class: "conn-row-title", text: a.display_name || a.id }),
        el("div", { class: "conn-row-sub", text: ep ? `${ep.host}:${ep.port}` : "未配置 SSH" }),
      ]),
      el("div", { class: "conn-row-status" }, connStateBadges(a, ep, testResult)),
      el("svg", {
        class: "conn-row-chev", viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "1.7",
      }, [el("path", { d: "m9 6 6 6-6 6" })]),
    ]);
    box.appendChild(row);
  });
}

function renderCredList(creds) {
  const box = $("ssh-creds");
  const count = $("ssh-creds-count");
  if (count) count.textContent = `${creds.length} 条凭据`;
  if (!box) return;
  box.innerHTML = "";
  if (!creds.length) {
    box.appendChild(emptyState("凭据库为空", "导入密码/私钥，或生成密钥对后绑定到主机。", el("button", {
      class: "btn primary", type: "button", text: "导入凭据",
      onclick: () => openDrawerForm("导入凭据", "credential-editor-form"),
    })));
    return;
  }
  creds.forEach((c) => {
    const row = el("button", {
      class: "conn-row", type: "button",
      onclick: () => openCredDetail(c),
    }, [
      el("div", { class: "conn-row-main" }, [
        el("div", { class: "conn-row-title", text: c.name || "(未命名)" }),
        el("div", { class: "conn-row-sub", text: `id: ${c.id.slice(0, 12)}…` }),
      ]),
      el("div", { class: "conn-row-status" }, [
        badge(c.kind === "private_key" ? "私钥" : "密码", c.kind === "private_key" ? "ok" : "warn"),
      ]),
      el("svg", {
        class: "conn-row-chev", viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "1.7",
      }, [el("path", { d: "m9 6 6 6-6 6" })]),
    ]);
    box.appendChild(row);
  });
}

async function renderConnections() {
  const view = renderConnections.view || (renderConnections.view = { sequence: 0, hosts: new Map(), credentials: new Map(), testResults: new Map() });
  const sequence = ++view.sequence;
  const feedback = $("connections-load-error");
  const [assetRes, credRes, roleRes, groupRes] = await Promise.all([
    api("/api/assets").catch(() => ({ ok: false })),
    api("/api/ssh/credentials").catch(() => ({ ok: false })),
    api("/api/ssh/roles").catch(() => ({ ok: false })),
    api("/api/ssh/account-groups").catch(() => ({ ok: false })),
  ]);
  if (sequence !== view.sequence) return;
  const errors = [];
  if (!assetRes?.ok) errors.push("主机列表暂时无法加载，已保留当前列表。");
  if (!credRes?.ok) errors.push("凭据库暂时无法加载，已保留当前列表。");
  if (!roleRes?.ok) errors.push("账号组暂时无法加载。");
  if (!groupRes?.ok) errors.push("账号组成员暂时无法加载，已保留当前列表。");
  if (feedback) { feedback.textContent = errors.join(" "); feedback.classList.toggle("hidden", !errors.length); }

  const hosts = (assetRes && assetRes.ok && assetRes.assets) || view.hostsSnapshot || [];
  if (assetRes?.ok) view.hostsSnapshot = assetRes.assets || [];
  const creds = (credRes && credRes.ok && credRes.credentials) || view.credentialsSnapshot || [];
  if (credRes?.ok) view.credentialsSnapshot = credRes.credentials || [];
  if (roleRes?.ok) view.rolesSnapshot = roleRes.roles || [];
  const roles = view.rolesSnapshot || [{ name: "default", label: "默认" }];

  renderAccountGroups(groupRes, { hosts, creds, roles, view });
  syncConnFormSelects({ hosts, creds, roles, groups: view.groupsSnapshot || [] });

  // Tab 计数
  const groups = view.groupsSnapshot || [];
  const subBtns = document.querySelectorAll("#connections-subnav .subtab");
  const subLabels = { hosts: "主机", groups: "账号组", creds: "凭据库", nodewatch: "节点守望" };
  subBtns.forEach((b) => {
    const k = b.dataset.sub;
    const n = k === "hosts" ? hosts.length : k === "groups" ? groups.length : k === "creds" ? creds.length : null;
    b.textContent = n != null ? `${subLabels[k]} ${n}` : subLabels[k] || k;
  });

  renderHostList(hosts);
  renderCredList(creds);
}

function openCredentialRotation(credential) {
  const isPassword = credential.kind === "password";
  const form = el("form", { class: "connection-editor" });
  const input = isPassword
    ? el("input", { type: "password", autocomplete: "new-password", required: "", placeholder: "输入新密码" })
    : el("textarea", { rows: 6, autocomplete: "off", required: "", placeholder: "粘贴完整私钥 PEM，保留换行" });
  const label = el("label", {}, [document.createTextNode(isPassword ? "新密码" : "新私钥"), input]);
  const error = el("p", { class: "error", role: "alert" });
  const save = el("button", { type: "submit", class: "btn primary", text: "保存凭据" });
  let pending = false;
  form.appendChild(label); form.appendChild(error); form.appendChild(save);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (pending || form.isConnected === false || $("modal")?.classList.contains("hidden")) return;
    const secret = input.value || "";
    if (!secret) { error.textContent = isPassword ? "请输入新密码。" : "请粘贴完整私钥。"; return; }
    pending = true; save.disabled = true; error.textContent = "";
    try {
      const result = await api("/api/ssh/credentials/rotate", { method: "POST", body: JSON.stringify({ id: credential.id, secret }) });
      if (form.isConnected === false || $("modal")?.classList.contains("hidden")) return;
      if (!result.ok) { error.textContent = result.hint || result.error || "凭据未更新，请重试。"; return; }
      input.value = "";
      showModal("凭据已更新", [el("p", { text: "后续连接将使用更新后的凭据。" })]);
      renderConnections();
    } catch (_) { if (form.isConnected !== false) error.textContent = "保存失败，原凭据保持不变，请重试。"; }
    finally { pending = false; save.disabled = false; }
  });
  showModal("更新凭据 · " + (credential.name || credential.id), [form]);
}

on("connections-add-open", "click", () => {
  openDrawerForm("添加主机", "host-add-form");
  $("host-id")?.focus();
});
on("group-create-open", "click", () => {
  openDrawerForm("新建账号组", "account-group-create");
  $("ag-name")?.focus();
});
on("cred-import-open", "click", () => {
  openDrawerForm("导入凭据", "credential-editor-form");
  $("ssh-cred-name")?.focus();
});
on("cred-gen-open", "click", () => {
  openDrawerForm("生成密钥对", "credential-editor-form");
  $("ssh-cred-name")?.focus();
});
on("conn-host-search", "input", () => {
  const view = renderConnections.view;
  if (view && view.hostsSnapshot) renderHostList(view.hostsSnapshot);
});
function syncCredentialSecretEditor() {
  const current = $("ssh-cred-secret"), kind = $("ssh-cred-kind")?.value;
  if (!current) return;
  const multiline = kind === "private_key" || kind === "key";
  if ((current.tagName === "TEXTAREA") === multiline) return;
  const replacement = multiline
    ? el("textarea", { id: "ssh-cred-secret", rows: 5, class: "secret-editor", autocomplete: "off", placeholder: "粘贴完整私钥 PEM，保留换行" })
    : el("input", { id: "ssh-cred-secret", type: "password", autocomplete: "new-password", placeholder: "输入密码" });
  current.replaceWith(replacement);
}
on("ssh-cred-kind", "change", syncCredentialSecretEditor);

on("host-auth", "change", () => {
  const m = $("host-auth").value;
  $("host-auth-password-wrap").classList.toggle("hidden", m !== "password");
  $("host-auth-key-wrap").classList.toggle("hidden", m !== "key");
  $("host-auth-cred-wrap").classList.toggle("hidden", m !== "cred");
});

on("role-add-btn", "click", () => {
  $("role-add-form").classList.remove("hidden");
});
on("role-cancel-btn", "click", () => {
  $("role-add-form").classList.add("hidden");
});
on("role-save-btn", "click", async () => {
  const body = {
    name: $("role-name").value.trim(),
    label: $("role-label").value.trim(),
    description: ($("role-desc") && $("role-desc").value.trim()) || "",
    kind: "custom",
  };
  if (!body.name) return;
  const r = await api("/api/ssh/roles", { method: "POST", body: JSON.stringify(body) });
  if (!r.ok) {
    showModal("添加账号组失败", [el("pre", { text: JSON.stringify(r, null, 2) })]);
    return;
  }
  $("role-name").value = "";
  $("role-label").value = "";
  if ($("role-desc")) $("role-desc").value = "";
  $("role-add-form").classList.add("hidden");
  renderConnections();
});

on("ag-create-btn", "click", async () => {
  const msg = $("ag-msg");
  const body = {
    name: ($("ag-name").value || "").trim(),
    label: ($("ag-label").value || "").trim(),
    description: ($("ag-desc").value || "").trim(),
    kind: "custom",
  };
  if (!body.name) { if (msg) msg.textContent = "请填写账号组名称"; return; }
  const r = await api("/api/ssh/roles", { method: "POST", body: JSON.stringify(body) });
  if (!r.ok) {
    if (msg) { msg.textContent = "创建失败：" + (r.message || r.error || ""); msg.classList.add("error"); }
    return;
  }
  $("ag-name").value = ""; $("ag-label").value = ""; $("ag-desc").value = "";
  if (msg) { msg.textContent = "账号组已创建，可在 Agent 设置里选用"; msg.classList.remove("error"); }
  renderConnections();
});

on("ag-assign-btn", "click", async () => {
  const msg = $("ag-msg");
  const group = ($("ag-assign-group").value || "").trim();
  const asset = ($("ag-assign-asset").value || "").trim();
  if (!group || !asset) { if (msg) msg.textContent = "请选择账号组和主机"; return; }
  const body = {
    group,
    asset_id: asset,
    credential_id: ($("ag-assign-cred").value || "").trim(),
    username: ($("ag-assign-user").value || "root").trim(),
  };
  const r = await api("/api/ssh/account-groups/assign", { method: "POST", body: JSON.stringify(body) });
  if (!r.ok) {
    if (msg) { msg.textContent = "挂载失败：" + (r.message || r.error || ""); msg.classList.add("error"); }
    return;
  }
  if (msg) { msg.textContent = "已挂进账号组"; msg.classList.remove("error"); }
  renderConnections();
});

on("host-add-btn", "click", async () => {
  const msg = $("host-add-msg");
  const authMode = $("host-auth").value;
  const body = {
    id: $("host-id").value.trim(),
    display_name: $("host-name").value.trim(),
    host: $("host-addr").value.trim(),
    port: Number($("host-port").value || 22),
    username: $("host-user").value.trim() || "root",
    role: $("host-role").value,
    credential_id: "",
  };
  if (authMode === "password") {
    body.password = $("host-password").value;
  } else if (authMode === "key") {
    body.private_key = $("host-private-key").value;
  } else if (authMode === "cred") {
    body.credential_id = $("host-cred").value || "";
  }
  if (!body.id || !body.host) {
    msg.textContent = "请填写主机 ID 和地址";
    return;
  }
  if (authMode === "password" && !body.password) {
    msg.textContent = "请填写 SSH 密码（或切换认证方式）";
    return;
  }
  if (authMode === "key" && !body.private_key) {
    msg.textContent = "请粘贴私钥（或切换认证方式）";
    return;
  }
  msg.textContent = "添加中…";
  const r = await api("/api/assets", { method: "POST", body: JSON.stringify(body) });
  if (r.ok) {
    msg.textContent = `已添加主机 ${r.asset_id}` + (r.credential_id ? "（已保存凭据）" : "");
    $("host-id").value = "";
    $("host-name").value = "";
    $("host-addr").value = "";
    $("host-user").value = "";
    $("host-password").value = "";
    $("host-private-key").value = "";
  } else {
    msg.textContent = "失败: " + (r.error || "unknown");
  }
  renderConnections();
  loadMeta();
});

on("ssh-cred-save", "click", async () => {
  const body = {
    name: $("ssh-cred-name").value.trim(),
    kind: $("ssh-cred-kind").value,
    secret: $("ssh-cred-secret").value,
    public_key: "",
  };
  if (!body.secret) { showModal("提示", [el("p", { text: "请输入密码或私钥" })]); return; }
  const r = await api("/api/ssh/credentials", { method: "POST", body: JSON.stringify(body) });
  $("ssh-cred-secret").value = "";
  showModal("凭据导入", [el("pre", { text: JSON.stringify({ ok: r.ok, id: r.credential && r.credential.id, kind: r.credential && r.credential.kind, error: r.error }, null, 2) })]);
  renderConnections();
});

on("ssh-cred-gen", "click", async () => {
  const name = $("ssh-cred-name").value.trim() || "ayana";
  const r = await api("/api/ssh/credentials/generate", { method: "POST", body: JSON.stringify({ name }) });
  if (r.ok && r.credential && r.credential.public_key) {
    showModal("密钥对已生成", [
      el("p", { text: "私钥已加密入库。请把下面公钥部署到目标服务器：" }),
      el("pre", { text: r.credential.public_key }),
    ]);
  } else {
    showModal("生成失败", [el("pre", { text: JSON.stringify(r, null, 2) })]);
  }
  renderConnections();
});

on("ssh-test-btn", "click", async () => {
  const out = $("ssh-test-out");
  out.textContent = "测试中…";
  const assetId = $("ssh-test-asset").value;
  const role = $("ssh-test-role").value;
  const r = await testHostChannel(assetId, role);
  const summary = $("ssh-test-summary"); if (summary) { summary.textContent = r.ok ? "连接测试通过。" : (r.hint || r.detail || "连接测试未通过。"); summary.className = r.ok ? "workspace-feedback success" : "workspace-feedback error"; }
  out.textContent = `${r.ok ? "通" : "不通"} · ${r.channel} · ${r.hint || r.detail || ""}`;
});

/* ---- Web SSH Terminal (xterm.js) ---- */
const termState = {
  term: null,
  fit: null,
  ws: null,
  assetId: "",
  endpoint: null,
  accountGroup: "",
  generation: 0,
  visible: false,
  open: false,
};

function setTermStatus(text, cls) {
  const n = $("term-status");
  if (!n) return;
  n.textContent = text;
  n.className = "badge " + (cls || "dim");
}

function releaseTerminal() {
  const ws = termState.ws;
  termState.ws = null;
  try {
    if (ws) {
      ws.onopen = ws.onmessage = ws.onclose = ws.onerror = null;
      ws.close();
    }
  } catch (_) {}
  try {
    if (termState.term) termState.term.dispose();
  } catch (_) {}
  termState.term = null;
  termState.fit = null;
  termState.open = false;
  setTermStatus("未连接", "dim");
}

function destroyTerminal(clearTarget = true) {
  // 先撤销所有异步回调的身份，再释放连接和终端。
  termState.generation++;
  if (clearTarget) {
    termState.visible = false;
    termState.assetId = "";
    termState.endpoint = null;
  }
  releaseTerminal();
}

function currentTerminalRequest(assetId, generation) {
  return termState.visible && termState.assetId === assetId && termState.generation === generation;
}

function ensureXterm() {
  const T = window.Terminal || (window.xterm && window.xterm.Terminal);
  const Fit = window.FitAddon && (window.FitAddon.FitAddon || window.FitAddon);
  if (!T) {
    showModal("无法打开终端", [el("p", { text: "xterm.js 未加载，请强制刷新页面。" })]);
    return null;
  }
  releaseTerminal();
  const term = new T({
    cursorBlink: true,
    fontSize: 13,
    fontFamily: "ui-monospace,SFMono-Regular,Menlo,Consolas,monospace",
    theme: {
      background: "#0c0c0c",
      foreground: "#e8eaed",
      cursor: "#6cb6ff",
      selectionBackground: "rgba(108,182,255,.35)",
    },
  });
  const container = $("term-container");
  container.innerHTML = "";
  term.open(container);
  let fit = null;
  if (Fit) {
    fit = new Fit();
    try {
      term.loadAddon(fit);
      fit.fit();
    } catch (_) {}
  }
  termState.term = term;
  termState.fit = fit;
  return term;
}

async function openTerminal(assetId, ep) {
  destroyTerminal();
  termState.assetId = assetId;
  termState.endpoint = ep || null;
  termState.accountGroup = ep && ep.role || "";
  termState.visible = true;
  const generation = termState.generation;
  const isCurrent = () => currentTerminalRequest(assetId, generation);
  $("term-title").textContent = `终端 · ${assetId}`;
  $("term-host-label").textContent = ep
    ? `${ep.username || ""}@${ep.host || ""}:${ep.port || 22}`
    : "";
  $("term-modal").classList.remove("hidden");
  $("term-container").innerHTML = "";
  setTermStatus("检查连接…", "warn");

  // 先检查权限 / host key
  let chk;
  try {
    chk = await api(`/api/terminal/check?asset_id=${encodeURIComponent(assetId)}`
      + (termState.accountGroup ? "&role=" + encodeURIComponent(termState.accountGroup) : ""));
  } catch (_) {
    chk = { ok: false, hint: "连接检查失败，请检查网络后重新连接。" };
  }
  if (!isCurrent()) return;
  if (chk.account_group) termState.accountGroup = chk.account_group;
  if (chk.detail === "host_key_untrusted" && chk.host_key_info) {
    setTermStatus("待信任指纹", "warn");
    showHostKeyDialog(assetId, chk, () => openTerminal(assetId, ep), isCurrent);
    return;
  }
  if (chk.detail === "host_key_changed") {
    setTermStatus("主机密钥变更", "bad");
    showHostKeyDialog(assetId, chk, () => openTerminal(assetId, ep), isCurrent);
    return;
  }
  if (!chk.ok) {
    setTermStatus("无法打开", "bad");
    $("term-container").innerHTML = "";
    $("term-container").appendChild(el("div", {
      class: "muted",
      style: "padding:20px",
      text: chk.hint || chk.error || "无法打开终端",
    }));
    return;
  }
  connectTerminal(assetId, generation);
}

function showHostKeyDialog(assetId, chk, onDone, isCurrent = () => true) {
  const info = chk.host_key_info || {};
  const changed = chk.detail === "host_key_changed";
  const kids = [];
  kids.push(el("p", {
    text: changed ? "主机密钥已变更，已阻止连接" : "首次连接，需要确认主机指纹",
    style: `font-size:16px;font-weight:600;color:${changed ? "var(--bad)" : "var(--ink)"}`,
  }));
  kids.push(el("p", {
    class: "muted",
    text: `主机 ${info.host || ""}:${info.port || ""}`,
  }));
  if (changed) {
    kids.push(el("p", { class: "small", text: "已保存：" }));
    kids.push(el("p", { class: "small", style: "font-family:monospace;color:var(--warn)", text: info.stored_fingerprint || "-" }));
    kids.push(el("p", { class: "small", text: "当前：" }));
    kids.push(el("p", { class: "small", style: "font-family:monospace;color:var(--bad)", text: info.current_fingerprint || "-" }));
    kids.push(el("p", { class: "muted small", text: "不会自动覆盖。确认服务器身份后再信任新指纹。" }));
  } else {
    kids.push(el("p", {
      style: "font-family:ui-monospace,Menlo,monospace;font-size:13px;margin:12px 0;padding:10px;background:rgba(255,255,255,.05);border-radius:8px",
      text: info.fingerprint || "(无法获取指纹)",
    }));
  }
  showModal(changed ? "安全警告" : "信任主机", kids);
  const actions = document.querySelector("#modal .modal-actions");
  actions.querySelectorAll(".btn-trust").forEach((b) => b.remove());
  const cancel = el("button", {
    class: "btn btn-trust", text: "取消",
    onclick: () => {
      $("modal").classList.add("hidden");
      actions.querySelectorAll(".btn-trust").forEach((b) => b.remove());
    },
  });
  const trust = el("button", {
    class: "btn primary btn-trust",
    text: changed ? "确认换机，信任新指纹" : "信任并连接",
    onclick: async () => {
      if (!isCurrent()) return;
      if (changed && !confirm("确认服务器身份无误？将覆盖旧指纹。")) return;
      trust.disabled = true;
      const t = await api("/api/ssh/endpoints/trust", {
        method: "POST",
        body: JSON.stringify({
          asset_id: assetId,
          ...(chk.account_group || termState.accountGroup ? { role: chk.account_group || termState.accountGroup } : {}),
          host_key_sha256: (changed ? info.current_fingerprint : info.fingerprint) || "",
          host_key_line: info.key_line || "",
        }),
      });
      if (!isCurrent()) return;
      actions.querySelectorAll(".btn-trust").forEach((b) => b.remove());
      $("modal").classList.add("hidden");
      if (!t.ok) {
        showModal("信任失败", [el("p", { text: t.error || "trust failed" })]);
        return;
      }
      if (onDone) onDone();
    },
  });
  actions.insertBefore(trust, actions.firstChild);
  actions.insertBefore(cancel, trust.nextSibling);
}

function connectTerminal(assetId, generation = termState.generation) {
  if (!currentTerminalRequest(assetId, generation)) return;
  const term = ensureXterm();
  if (!term) return;
  setTermStatus("连接中…", "warn");
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const url = `${proto}//${location.host}/ws/terminal?asset_id=${encodeURIComponent(assetId)}&cols=${term.cols}&rows=${term.rows}`
    + (termState.accountGroup ? "&role=" + encodeURIComponent(termState.accountGroup) : "");
  const ws = new WebSocket(url);
  ws.binaryType = "arraybuffer";
  termState.ws = ws;
  termState.open = true;
  const isCurrent = () => currentTerminalRequest(assetId, generation)
    && termState.ws === ws && termState.term === term;

  term.onData((data) => {
    if (isCurrent() && ws.readyState === 1) ws.send(new TextEncoder().encode(data));
  });
  term.onResize(({ cols, rows }) => {
    if (isCurrent() && ws.readyState === 1) ws.send(JSON.stringify({ type: "resize", cols, rows }));
  });

  ws.onopen = () => { if (isCurrent()) setTermStatus("等待会话…", "warn"); };
  ws.onmessage = (ev) => {
    if (!isCurrent()) return;
    if (typeof ev.data === "string") {
      let msg = null;
      try { msg = JSON.parse(ev.data); } catch (_) { return; }
      if (msg.type === "ready") {
        setTermStatus("已连接", "ok");
        $("term-host-label").textContent =
          `${msg.remote_user || ""}@${msg.host || ""}:${msg.port || ""} · ` +
          (msg.auth_method === "key" ? "密钥登录" : "密码登录");
      } else if (msg.type === "error") {
        setTermStatus("连接失败", "bad");
        term.write(`\r\n\x1b[31m[${msg.hint || msg.error || "错误"}]\x1b[0m\r\n`);
        if (msg.host_key_info) {
          showHostKeyDialog(assetId, msg,
            () => openTerminal(assetId, termState.endpoint), isCurrent);
        }
      } else if (msg.type === "closed") {
        setTermStatus("已断开", "dim");
        term.write(`\r\n\x1b[33m[连接已断开：${msg.reason || ""}]\x1b[0m\r\n`);
      }
    } else {
      term.write(new Uint8Array(ev.data));
    }
  };
  ws.onclose = () => {
    if (!isCurrent()) return;
    setTermStatus("已断开", "dim");
  };
  ws.onerror = () => {
    if (!isCurrent()) return;
    setTermStatus("连接错误", "bad");
  };
}

on("term-close", "click", () => {
  $("term-modal").classList.add("hidden");
  destroyTerminal();
});
on("term-disconnect", "click", () => {
  if (termState.ws && termState.ws.readyState === 1) {
    try { termState.ws.send(JSON.stringify({ type: "close" })); } catch (_) {}
    termState.ws.close();
  }
  destroyTerminal(false);
});
on("term-reconnect", "click", () => {
  if (termState.visible && termState.assetId) openTerminal(termState.assetId, termState.endpoint);
});

/* ---- modal ---- */

function sshFormModal(title, fields, onSubmit) {
  // fields: [{name,label,type,value,placeholder,required,help}]
  const wrap = el("div", {});
  const inputs = {};
  fields.forEach((f) => {
    const id = "sf_" + f.name;
    const input =
      f.type === "password"
        ? el("input", { id, type: "password", placeholder: f.placeholder || "", autocomplete: "new-password" })
        : f.type === "textarea"
          ? el("textarea", { id, placeholder: f.placeholder || "", rows: 4 })
          : el("input", {
              id,
              type: f.type || "text",
              placeholder: f.placeholder || "",
              value: f.value == null ? "" : String(f.value),
            });
    if (f.value != null && f.type !== "password" && f.type !== "textarea") input.value = String(f.value);
    if (f.required) input.required = true;
    inputs[f.name] = input;
    const lab = el("label", { style: "display:block;margin:8px 0 4px;font-size:12px;color:var(--dim)" }, [
      document.createTextNode(f.label + (f.required ? " *" : "")),
    ]);
    wrap.appendChild(lab);
    wrap.appendChild(input);
    if (f.help) {
      wrap.appendChild(el("div", { class: "muted small", style: "margin:2px 0 6px", text: f.help }));
    }
  });
  const err = el("p", { class: "error small", style: "margin-top:8px" });
  const okBtn = el("button", {
    class: "btn primary",
    text: "确定",
    onclick: async () => {
      err.textContent = "";
      const data = {};
      for (const k of Object.keys(inputs)) {
        const field = fields.find((entry) => entry.name === k);
        const raw = inputs[k].value || "";
        data[k] = field && (field.type === "password" || field.type === "textarea") ? raw : raw.trim();
        if (field?.required && !raw.trim()) { err.textContent = "请填写" + field.label; return; }
      }
      okBtn.disabled = true;
      try {
        const r = await onSubmit(data);
        if (r && r.ok === false) {
          err.textContent = (r.error || "失败") + (r.detail ? ": " + r.detail : "");
          okBtn.disabled = false;
          return;
        }
        closeModal();
        renderConnections();
      } catch (e) {
        err.textContent = String(e);
        okBtn.disabled = false;
      }
    },
  });
  const cancelBtn = el("button", { class: "btn ghost", text: "取消", onclick: () => closeModal() });
  wrap.appendChild(el("div", { style: "margin-top:14px;display:flex;gap:8px" }, [okBtn, cancelBtn]));
  wrap.appendChild(err);
  showModal(title, [wrap]);
}

function closeModal() { const m = document.getElementById("modal"); if (m) m.classList.add("hidden"); }


const pcProgressByHost = {};
const pcRunningByHost = {};

function pcProgressRender(box, steps) {
  // steps: [{key, label, status: pending|running|ok|fail|skip, detail}]
  box.innerHTML = "";
  const bar = el("div", {
    style: "height:8px;border-radius:6px;background:rgba(255,255,255,.08);margin:8px 0 12px;overflow:hidden",
  });
  const done = steps.filter((s) => s.status === "ok" || s.status === "skip").length;
  const total = Math.max(steps.length, 1);
  const pct = Math.round((done / total) * 100);
  bar.appendChild(el("div", {
    style: `height:100%;width:${pct}%;background:linear-gradient(90deg,#3d86e0,#3dd68c);transition:width .35s`,
  }));
  box.appendChild(bar);
  steps.forEach((s) => {
    const icon =
      s.status === "ok" ? "✓" :
      s.status === "fail" ? "✗" :
      s.status === "running" ? "…" :
      s.status === "skip" ? "−" : "·";
    const color =
      s.status === "ok" ? "var(--ok)" :
      s.status === "fail" ? "var(--bad)" :
      s.status === "running" ? "var(--warn)" : "var(--dim)";
    const row = el("div", {
      style: "display:flex;gap:10px;align-items:flex-start;padding:4px 0;font-size:13px",
    }, [
      el("span", { style: `width:18px;color:${color};font-weight:700`, text: icon }),
      el("div", {}, [
        el("div", { style: `color:${s.status === "pending" ? "var(--dim)" : "var(--ink)"}`, text: s.label }),
        s.detail ? el("div", { class: "muted small", style: "margin-top:2px", text: s.detail }) : null,
      ].filter(Boolean)),
    ]);
    box.appendChild(row);
  });
}

async function pcRunAdoptFlow(asset) {
  const box = $("monitor-install-box");
  if (!box || pcRunningByHost[asset]) return;
  pcRunningByHost[asset] = true;
  box.dataset.hostKey = asset;
  box.dataset.running = "1";
  if ($("monitor-detect")) $("monitor-detect").disabled = true;
  const steps = [
    { key: "detect", label: "1. 检测主机（Docker / 二进制 / 9100）", status: "pending" },
    { key: "install", label: "2. 安装 / 启动采集器", status: "pending" },
    { key: "register", label: "3. 注册到 Prometheus", status: "pending" },
    { key: "verify", label: "4. 验证是否采到指标", status: "pending" },
  ];
  const render = () => {
    pcProgressByHost[asset] = steps.map((step) => ({ ...step }));
    if (box.dataset.hostKey === asset) pcProgressRender(box, steps);
  };
  render();
  try {
  // 0. 前置：必须已有可用 Prometheus，否则提示需安装，不进入安装/注册
  const mon = await api("/api/setup/monitor");
  if (!mon || mon.prometheus_ok === false) {
    const hint = (mon && mon.prometheus_hint)
      || "未检测到可用的 Prometheus，请先安装并启动 Prometheus（或在「设置」中配置 prometheus_url）。";
    steps[0].status = "fail";
    steps[0].detail = hint;
    steps[1].status = "pending";
    steps[2].status = "pending";
    steps[3].status = "pending";
    render();
    return;
  }
  // 1 detect
  steps[0].status = "running";
  render();
  const det = await api("/api/promconfig/node-exporter/detect", {
    method: "POST",
    body: JSON.stringify({ asset_id: asset }),
  });
  if (!det.ok) {
    steps[0].status = "fail";
    steps[0].detail = String(det.error || "检测失败");
    render();
    return;
  }
  steps[0].status = "ok";
  steps[0].detail =
    "Docker=" + (det.docker ? "有" : "无") +
    " · 二进制=" + (det.binary || "无") +
    " · 9100=" + (det.port_9100 ? "在听" : "无") +
    " · 推荐=" + (det.recommend || "-");
  render();

  // 2 install（已运行则跳过）
  if (det.running || (det.port_9100 && det.binary)) {
    steps[1].status = "skip";
    steps[1].detail = "已在运行，跳过安装";
    render();
  } else if (det.recommend === "docker" || det.recommend === "binary") {
    steps[1].status = "running";
    steps[1].detail = det.recommend === "docker" ? "正在用 Docker 启动…" : "正在分发二进制并写 systemd…";
    render();
    const ir = await api("/api/promconfig/node-exporter/install", {
      method: "POST",
      body: JSON.stringify({ asset_id: asset, method: det.recommend }),
    });
    if (!ir.ok) {
      steps[1].status = "fail";
      steps[1].detail = String((ir.error || "") + " " + (ir.detail || ""));
      render();
      return;
    }
    steps[1].status = "ok";
    steps[1].detail = (ir.steps || []).map((s) => s.step).join(" → ") || "安装完成";
    render();
  } else {
    steps[1].status = "fail";
    steps[1].detail = "无法安装：无 Docker 且无二进制/安装包";
    render();
    return;
  }

  // 3 register
  steps[2].status = "running";
  steps[2].detail = "写入 file_sd 并热重载…";
  render();
  const ar = await api("/api/promconfig/node-exporter/adopt", {
    method: "POST",
    body: JSON.stringify({ asset_id: asset }),
  });
  if (!ar.ok && ar.error !== "no_metrics") {
    steps[2].status = "fail";
    steps[2].detail = String(ar.hint || ar.error || "注册失败");
    render();
    return;
  }
  steps[2].status = "ok";
  steps[2].detail = "地址 " + (ar.address || "-");
  render();

  // 4 verify
  steps[3].status = "running";
  steps[3].detail = "查询 up 指标…";
  render();
  const sc = ar.scrape || {};
  if (ar.ok && sc.has_metrics) {
    steps[3].status = "ok";
    steps[3].detail = "指标正常";
  } else {
    steps[3].status = "fail";
    steps[3].detail =
      (sc.hint || ar.hint || "未采到指标") +
      (sc.error ? " · " + sc.error : "");
  }
  render();
  } catch (_) {
    const step = steps.find((item) => item.status === "running");
    if (step) {
      step.status = "fail";
      step.detail = "连接中断，未能完成这一步。请核对主机状态后重试。";
      render();
    }
  } finally {
    pcRunningByHost[asset] = false;
    if (box.dataset.hostKey === asset) {
      box.dataset.running = "0";
      if ($("monitor-detect")) $("monitor-detect").disabled = false;
    }
    if (monitorState.host === asset && state.tab === "monitor" && state.monitorSub === "metrics") renderMonitor();
  }
}

function showModal(title, children) {
  const footer = $("modal") && $("modal").querySelector(".modal-card > .modal-actions");
  if (footer) Array.from(footer.children).forEach((node) => { if (node.id !== "modal-close") node.remove(); });
  const closeButton = $("modal-close"); if (closeButton) closeButton.classList.remove("hidden");
  $("modal-title").textContent = title;
  const body = $("modal-body");
  body.innerHTML = "";
  (children || []).forEach((c) => body.appendChild(c));
  $("modal").classList.remove("hidden");
}
on("modal-close", "click", () => {
  $("modal").classList.add("hidden");
  setTabHash(state.tab, "");
  document.querySelectorAll(".modal-actions .btn-trust").forEach((b) => b.remove());
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("modal").classList.contains("hidden")) {
    e.preventDefault();
    $("modal").classList.add("hidden");
    setTabHash(state.tab, "");
    document.querySelectorAll(".modal-actions .btn-trust").forEach((b) => b.remove());
  }
});

/* ---- 主机监控 ---- */
const monitorState = {
  host: "",
  range: "1h",
  hosts: [],
  autoTimer: null,
  requestVersion: 0,
};

function metricStateBadge(st) {
  const map = {
    ok: ["正常", "ok"],
    warn: ["偏高", "warn"],
    bad: ["异常", "bad"],
    fail: ["异常", "bad"],
    stale: ["样本过期", "warn"],
    unknown: ["状态待确认", "warn"],
    disabled: ["已停用", "dim"],
    not_enabled: ["未启用", "dim"],
    no_data: ["暂无数据", "dim"],
    partial_no_data: ["部分未观测", "warn"],
    collect_error: ["采集失败", "bad"],
  };
  const [t, c] = map[st] || [st, "dim"];
  return badge(t, c);
}

function fmtMetricVal(m) {
  if (!m || m.value === null || m.value === undefined) return "—";
  if (m.state === "not_enabled") return "—";
  const v = m.value;
  if (m.unit === "%") return v.toFixed(1);
  if (m.unit === "B/s") {
    const units = ["B/s", "KB/s", "MB/s", "GB/s"];
    let x = Math.abs(v), i = 0;
    while (x >= 1024 && i < units.length - 1) { x /= 1024; i++; }
    return x.toFixed(i === 0 ? 0 : 1);
  }
  if (m.key && String(m.key).startsWith("load")) return v.toFixed(2);
  return Number(v).toFixed(1);
}

function fmtMetricUnit(m) {
  if (!m || m.state === "not_enabled") return "";
  if (!m || m.value === null || m.value === undefined) return m && m.unit ? m.unit : "";
  const v = m.value;
  if (m.unit === "B/s") {
    const units = ["B/s", "KB/s", "MB/s", "GB/s"];
    let x = Math.abs(v), i = 0;
    while (x >= 1024 && i < units.length - 1) { x /= 1024; i++; }
    return units[i];
  }
  return m.unit || "";
}

function drawSpark(canvas, seriesList, interactive) {
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 220, h = canvas.clientHeight || 64;
  canvas.width = w * dpr; canvas.height = h * dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const all = (seriesList || []).flatMap((s) => s.points || []);
  if (all.length < 2) {
    ctx.strokeStyle = "rgba(255,255,255,.12)";
    ctx.beginPath(); ctx.moveTo(0, h / 2); ctx.lineTo(w, h / 2); ctx.stroke();
    ctx.fillStyle = "rgba(255,255,255,.25)";
    ctx.font = "11px sans-serif";
    ctx.fillText("暂无历史数据", 8, h / 2 - 8);
    return;
  }
  const vs = all.map((p) => p.v);
  let min = Math.min(...vs), max = Math.max(...vs);
  if (max - min < 1e-9) { max = min + 1; }
  const padL = 36, padR = 8, padT = 12, padB = 16;
  const x0 = Math.min(...all.map((p) => p.t)), x1 = Math.max(...all.map((p) => p.t));
  const plotW = Math.max(10, w - padL - padR);
  const plotH = Math.max(10, h - padT - padB);

  // 纵轴刻度
  ctx.fillStyle = "rgba(255,255,255,.35)";
  ctx.font = "9px sans-serif";
  ctx.textAlign = "left";
  ctx.fillText(fmtNum(max), 2, padT - 2);
  ctx.fillText(fmtNum(min), 2, h - 2);
  // 横轴时刻
  const tLabel = (t) => {
    const d = new Date(t * 1000);
    return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  };
  ctx.fillText(tLabel(x0), padL, h - 2);
  ctx.textAlign = "right";
  ctx.fillText(tLabel(x1), w - padR, h - 2);
  ctx.textAlign = "left";

  // 网格
  ctx.strokeStyle = "rgba(255,255,255,.06)";
  ctx.lineWidth = 1;
  [0.25, 0.5, 0.75].forEach((g) => {
    const y = padT + plotH * g;
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
  });

  const mapX = (t) => padL + ((t - x0) / Math.max(x1 - x0, 1e-9)) * plotW;
  const mapY = (v) => padT + plotH - ((v - min) / (max - min)) * plotH;

  (seriesList || []).forEach((s) => {
    const points = s.points || [];
    if (points.length < 2) return;
    const color = s.color || "#6cb6ff";
    ctx.beginPath();
    points.forEach((p, i) => {
      const x = mapX(p.t), y = mapY(p.v);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = color; ctx.lineWidth = 1.5; ctx.stroke();
    ctx.lineTo(mapX(points[points.length - 1].t), padT + plotH);
    ctx.lineTo(mapX(points[0].t), padT + plotH);
    ctx.closePath();
    ctx.fillStyle = color + "18"; ctx.fill();
  });

  // 悬停
  if (interactive) {
    canvas.onmousemove = (ev) => {
      const rect = canvas.getBoundingClientRect();
      const mx = ev.clientX - rect.left;
      // 找最近点
      let best = null, bestDist = 1e9;
      (seriesList || []).forEach((s) => {
        (s.points || []).forEach((p) => {
          const d = Math.abs(mapX(p.t) - mx);
          if (d < bestDist) { bestDist = d; best = { p, s }; }
        });
      });
      if (!best) return;
      drawSpark(canvas, seriesList, true);
      const c2 = canvas.getContext("2d");
      const px = mapX(best.p.t), py = mapY(best.p.v);
      c2.strokeStyle = "rgba(255,255,255,.35)";
      c2.beginPath(); c2.moveTo(px, padT); c2.lineTo(px, padT + plotH); c2.stroke();
      c2.fillStyle = best.s.color || "#6cb6ff";
      c2.beginPath(); c2.arc(px, py, 3, 0, Math.PI * 2); c2.fill();
      const label = `${best.s.label || ""} ${fmtNum(best.p.v)} · ${tLabel(best.p.t)}`;
      c2.font = "11px sans-serif";
      const tw = c2.measureText(label).width;
      const bx = Math.min(Math.max(4, px - tw / 2), w - tw - 8);
      c2.fillStyle = "rgba(0,0,0,.72)";
      c2.fillRect(bx, 2, tw + 8, 18);
      c2.fillStyle = "#e8eaed";
      c2.fillText(label, bx + 4, 15);
    };
    canvas.onmouseleave = () => drawSpark(canvas, seriesList, true);
  }
}

function fmtNum(v) {
  if (v == null || v !== v) return "-";
  const x = Math.abs(v);
  if (x >= 1e9) return (v / 1e9).toFixed(1) + "G";
  if (x >= 1e6) return (v / 1e6).toFixed(1) + "M";
  if (x >= 1e3) return (v / 1e3).toFixed(1) + "k";
  if (x >= 100) return v.toFixed(0);
  if (x >= 10) return v.toFixed(1);
  return v.toFixed(2);
}

function metricCard(m, seriesList) {
  // seriesList: [{key,label,points,color,value,state}] 可选多序列
  const card = el("div", { class: "metric-card expandable" });
  const title = m.label || m.key;
  const top = el("div", { class: "top" }, [
    el("div", { class: "name", text: title }),
    metricStateBadge(m.state),
  ]);
  card.appendChild(top);
  const valWrap = el("div", { class: "val" });
  if (seriesList && seriesList.length > 1) {
    seriesList.forEach((s, i) => {
      if (i) valWrap.appendChild(el("span", { class: "unit", text: "  ·  " }));
      const unit = s.unit || "";
      valWrap.appendChild(el("span", {
        text: `${s.label || s.key} ${fmtNum(s.value)}`,
        style: "font-size:13px",
      }));
      if (unit) valWrap.appendChild(el("span", { class: "unit", text: " " + unit }));
    });
  } else {
    valWrap.appendChild(document.createTextNode(fmtMetricVal(m)));
    valWrap.appendChild(el("span", { class: "unit", text: " " + fmtMetricUnit(m) }));
  }
  card.appendChild(valWrap);
  if (m.state === "not_enabled") {
    card.appendChild(el("div", { class: "muted small", text: "未启用" }));
    return card;
  }
  if (m.state === "no_data") {
    const hasHist = (m.points || []).length > 0;
    card.appendChild(el("div", {
      class: "muted small",
      text: hasHist ? "当前无数据 · 以下为历史趋势" : "暂无数据",
    }));
  }
  // 图例
  if (seriesList && seriesList.length > 1) {
    const legend = el("div", { style: "display:flex;gap:10px;flex-wrap:wrap;margin:2px 0 4px" });
    seriesList.forEach((s) => {
      const item = el("span", {
        style: `font-size:10px`,
        text: "● " + (s.label || s.key),
      });
      item.style.color = s.color || "#6cb6ff";
      legend.appendChild(item);
    });
    card.appendChild(legend);
  }
  const canvas = el("canvas", { class: "metric-canvas" });
  canvas.style.width = "100%";
  canvas.style.height = "64px";
  card.appendChild(canvas);
  const list = seriesList && seriesList.length
    ? seriesList
    : [{
        points: m.points || [],
        color: m.state === "bad" ? "#f07178" : m.state === "warn" ? "#e5c07b" : "#6cb6ff",
        label: m.label || m.key,
      }];
  setTimeout(() => drawSpark(canvas, list), 0);
  card.onclick = (e) => {
    if (e.target.closest("button, select, input, a")) return;
    openMetricExpand(title, m, list);
  };
  return card;
}

function openMetricExpand(title, m, seriesList) {
  const kids = [];
  kids.push(el("p", {
    class: "muted small",
    text: `${title} · 当前 ${fmtNum(m.value)}${fmtMetricUnit(m) ? " " + fmtMetricUnit(m) : ""} · 状态 ${metricStateBadgeText(m.state)}`,
  }));
  const canvas = el("canvas", {});
  canvas.style.width = "100%";
  canvas.style.height = "220px";
  canvas.style.background = "rgba(255,255,255,.03)";
  canvas.style.borderRadius = "8px";
  kids.push(canvas);
  kids.push(el("p", {
    class: "muted small",
    text: "悬停曲线可查看数值。时间范围可在资源页切换。",
  }));
  showModal(title, kids);
  setTimeout(() => drawSpark(canvas, seriesList || [], true), 30);
}

function metricStateBadgeText(st) {
  return {
    ok: "正常", warn: "偏高", bad: "异常", no_data: "暂无数据",
    not_enabled: "未启用", collect_error: "采集故障", not_configured: "监控未接入",
    partial_no_data: "部分缺测",
  }[st] || st || "—";
}

/** 合并指标卡片：Load 1/5/15、Disk R/W、Net Rx/Tx；无数据沉底 */
function buildMetricGroups(metrics) {
  const groups = [];
  const used = new Set();
  const put = (key, seriesKeys, label) => {
    const ms = seriesKeys.map((k) => metrics[k]).filter(Boolean);
    if (!ms.length) return;
    seriesKeys.forEach((k) => used.add(k));
    const states = ms.map((m) => m.state);
    const rank = { collect_error: 5, bad: 4, warn: 3, no_data: 2, not_configured: 2, ok: 1, not_enabled: 0, partial_no_data: 2 };
    const enabledStates = states.filter((value) => value !== "not_enabled");
    const worst = enabledStates.length
      ? enabledStates.reduce((a, b) => (rank[b] || 0) > (rank[a] || 0) ? b : a, enabledStates[0])
      : "not_enabled";
    const palette = ["#6cb6ff", "#e5c07b", "#3dd68c", "#c4b5fd"];
    const seriesList = ms.map((m, i) => ({
      key: m.key,
      label: (m.label || m.key).replace(/^.*[·\s]/, ""),
      points: m.points || [],
      color: palette[i % palette.length],
      value: m.value,
      unit: m.unit || "",
      state: m.state,
    }));
    const head = {
      key,
      label,
      state: worst,
      value: ms[0].value,
      unit: ms[0].unit || "",
      points: ms[0].points || [],
    };
    groups.push({ head, seriesList, rank: rank[worst] || 0, hasData: ms.some((m) => (m.points || []).length) });
  };
  put("cpu", ["cpu"], "CPU 使用率");
  put("memory", ["memory"], "内存使用率");
  put("disk", ["disk"], "磁盘使用率(最大)");
  put("swap", ["swap"], "Swap 使用率");
  put("load", ["load1", "load5", "load15"], "负载 1/5/15");
  put("disk_io", ["disk_read", "disk_write"], "磁盘 读/写");
  put("net", ["net_rx", "net_tx"], "网络 收/发");
  // 其余未归组
  Object.keys(metrics).forEach((k) => {
    if (used.has(k) || !metrics[k]) return;
    groups.push({ head: metrics[k], seriesList: null, rank: 0, hasData: (metrics[k].points || []).length > 0 });
  });
  // 排序：异常 > 警告 > 正常有数据 > 无数据/未启用
  groups.sort((a, b) => {
    const aEmpty = !a.hasData || a.head.state === "no_data" || a.head.state === "not_enabled";
    const bEmpty = !b.hasData || b.head.state === "no_data" || b.head.state === "not_enabled";
    if (aEmpty !== bEmpty) return aEmpty ? 1 : -1;
    return (b.rank || 0) - (a.rank || 0);
  });
  return groups;
}

function monitorHostPresentation(host) {
  const health = host.health || {};
  const states = {
    ok: ["正常", "ok"], warn: ["偏高", "warn"], bad: ["异常", "bad"],
    no_data: ["暂无数据", "dim"], collect_error: ["采集故障", "err"],
    not_configured: ["监控未接入", "dim"],
    partial_no_data: ["部分未观测", "warn"], unknown: ["观测不全", "warn"],
  };
  const [label, cls] = states[health.state || host.state] || ["状态暂不可用", "dim"];
  let text = health.label || label;
  // 示例资产（demo-* 未填主机）不伪装成真实故障
  const id = String(host.asset_id || "");
  const hasHost = !!(host.host || (host.asset && host.asset.host));
  if (id.startsWith("demo-") && !hasHost) text = "示例 · 未接入";
  return { label: text, cls: health.cls || cls };
}

function renderMonitorHostControls() {
  const strip = $("monitor-hosts-strip");
  if (strip) {
    strip.innerHTML = "";
    monitorState.hosts.forEach((item) => {
      const presentation = monitorHostPresentation(item);
      const label = (item.display_name || item.asset_id) + " · " + presentation.label;
      strip.appendChild(el("button", {
        type: "button", class: "monitor-chip" + (item.asset_id === monitorState.host ? " active" : ""),
        title: label, "aria-label": label, onclick: () => selectMonitorHost(item.asset_id),
      }, [el("span", { class: "dot " + presentation.cls }), el("span", { text: item.display_name || item.asset_id })]));
    });
  }
  fillSelect("monitor-host", monitorState.hosts.map((item) => ({
    v: item.asset_id, t: (item.display_name || item.asset_id) + " · " + monitorHostPresentation(item).label,
  })));
  if ($("monitor-host")) $("monitor-host").value = monitorState.host;
}

function selectMonitorHost(assetId) {
  monitorState.host = assetId;
  const select = $("monitor-host");
  if (select) select.value = assetId;
  syncChecksAsset();
  return renderMonitor();
}

function syncMonitorOnboarding(assetId, visible) {
  const section = $("monitor-onboard");
  if (section) section.classList.toggle("hidden", !visible);
  const host = monitorState.hosts.find((item) => item.asset_id === assetId) || {};
  const changed = (($("pc-ne-asset") || {}).value || "") !== assetId
    || (($("monitor-install-box") || {}).dataset || {}).hostKey !== assetId;
  fillSelect("pc-ne-asset", assetId ? [{ v: assetId, t: host.display_name || checkHostLabel(assetId) }] : []);
  if (changed) pcFillRegisterAddr();
  const box = $("monitor-install-box");
  if (box) {
    if (box.dataset.hostKey !== assetId && $("promconfig-ne")) $("promconfig-ne").innerHTML = "";
    box.dataset.hostKey = assetId;
    box.dataset.running = pcRunningByHost[assetId] ? "1" : "0";
    if (pcProgressByHost[assetId] && pcProgressByHost[assetId].length) pcProgressRender(box, pcProgressByHost[assetId]);
    else box.innerHTML = "";
  }
  const button = $("monitor-detect");
  if (button) button.disabled = !!pcRunningByHost[assetId];
}

function monitorHasCurrentMetrics(res) {
  return [res.overview, res.history].some((section) => section && Object.values(section.metrics || {}).some((metric) =>
    metric && typeof metric.value === "number" && Number.isFinite(metric.value)
    && !["no_data", "not_enabled", "collect_error", "not_configured"].includes(metric.state)));
}

function renderMonitorMetrics(body, res, range) {
  body.innerHTML = "";
  if (!res.ok) {
    body.appendChild(el("p", { class: "error", text: humanFormError(res, "暂时无法读取主机资源，业务检查仍可在下方查看。") }));
    return;
  }
  const history = res.history || {}, overview = res.overview || {};
  const bannerState = history.state || overview.state;
  if (bannerState === "not_configured" || res.monitor_not_configured) body.appendChild(el("div", {
    class: "banner",
    text: "暂无当前资源数据：CPU、内存等指标需接入资源采集后显示。原生业务检查独立显示在下方。",
  }));
  else if (bannerState === "collect_error") body.appendChild(el("div", {
    class: "banner warn", text: "资源采集暂不可用，请检查采集器和监控连接。下方业务检查单独显示。",
  }));
  else if (!monitorHasCurrentMetrics(res)) body.appendChild(el("div", {
    class: "banner", text: "这台主机暂无当前资源数据，可以使用上方入口接入资源采集。原生业务检查独立显示在下方。",
  }));
  if (res.sample) body.appendChild(el("div", {
    class: "banner",
    text: "这是示例资产（未配置真实主机地址），不代表线上故障。请在「连接」页登记实际主机。",
  }));
  if (Array.isArray(res.panels)) {
    renderDashboardPanels(body, res.panels, monitorState.host);
  } else if (monitorHasCurrentMetrics(res) || Object.values(history.metrics || {}).some((metric) => (metric.points || []).length > 0)) {
    const grid = el("div", { class: "metric-grid" });
    buildMetricGroups(history.metrics || {}).forEach((group) => grid.appendChild(metricCard(group.head, group.seriesList)));
    body.appendChild(grid);
  }
  body.appendChild(el("p", { class: "muted small", text: `时间范围 ${range} · ` + (Array.isArray(res.panels) ? "各面板按配置读取数据" : "数据源 Prometheus / Node Exporter") }));
}

function businessCheckState(item) {
  if (item.source === "ayana" && item.enabled === false) return "disabled";
  if (item.state) return item.state;
  if (item.source === "ayana") return !item.enabled ? "disabled" : !item.last_at ? "no_data" : item.last_state;
  return item.state || "no_data";
}

function businessStatePresentation(value) {
  const states = {
    ok: ["正常", "ok"], fail: ["异常", "bad"], stale: ["样本过期", "warn"],
    no_data: ["暂无结果", "dim"], collect_error: ["采集失败", "err"],
    not_configured: ["监控未接入", "dim"],
    unknown: ["未能确定结果", "warn"], disabled: ["已停用", "dim"],
  };
  const [label, cls] = states[value] || ["暂无结果", "dim"];
  return { label, cls };
}

function renderMonitorBusiness(res, assetId) {
  const box = $("monitor-business");
  if (!box) return;
  box.innerHTML = "";
  if (!res.ok) {
    box.appendChild(el("p", { class: "error", text: humanFormError(res, "业务状态暂时无法读取，请稍后刷新。") }));
    return;
  }
  const items = (res.items || []).filter((item) => !item.asset_id || item.asset_id === assetId);
  box.appendChild(el("p", { class: "muted small", text: "主机「" + ((res.asset || {}).display_name || checkHostLabel(assetId)) + "」 · 共 " + items.length + " 项业务检查" }));
  // A source may fail several metric queries in one refresh. Show its status once,
  // regardless of how many queries (or the warnings compatibility field) report it.
  const sourceIssues = new Map();
  [...(res.errors || []), ...(res.warnings || [])].forEach((issue) => {
    const source = issue.source || "unknown";
    if (!sourceIssues.has(source)) sourceIssues.set(source, issue);
  });
  sourceIssues.forEach((issue, source) => {
    const optional = source === "prometheus";
    const label = optional ? "Prometheus（可选来源）" : source === "ayana" ? "Ayana 原生检查" : "业务检查来源";
    box.appendChild(el("p", {
      class: "monitor-source-status small " + (optional ? "muted" : "error"),
      role: "status", text: label + "：" + humanFormError(issue, "暂时无法读取此来源的检查结果。").slice(0, 240)
        + (optional ? " 原生业务检查仍单独显示，资源趋势需接入此来源后查看。" : ""),
    }));
  });
  if (!items.length) {
    box.appendChild(el("p", { class: "muted small", text: sourceIssues.size
      ? "当前可读取的来源中还没有业务检查。" : "这台主机还没有业务检查，可点击「配置业务检查」添加。" }));
    return;
  }
  const table = el("table", { class: "table" }, [el("tr", {}, [
    el("th", { text: "检查" }), el("th", { text: "来源" }), el("th", { text: "状态" }),
    el("th", { text: "最近结果" }), el("th", { text: "操作" }),
  ])]);
  items.forEach((item) => {
    const status = businessStatePresentation(businessCheckState(item));
    const native = item.source === "ayana";
    const recent = native ? checkRecentResult(item) : el("div", { class: "small", text: item.last_at ? fmtTime(item.last_at) : "尚无样本" });
    if (!native && (item.labels || item.metric)) recent.appendChild(el("details", { class: "assist-debug" }, [
      el("summary", { text: "高级：采集详情" }),
      el("pre", { class: "code-block", text: JSON.stringify({ labels: item.labels, metric: item.metric }, null, 2) }),
    ]));
    table.appendChild(el("tr", {}, [
      el("td", { class: "small" }, [el("div", { text: item.name || "业务检查" }), el("div", {
        class: "muted small", text: native ? checkTypeLabel(item) : item.kind === "proxy" ? "代理连通性" : item.kind === "mysql" ? "MySQL 状态" : "服务探测",
      })]),
      el("td", {}, [badge(native ? "Ayana 原生" : "Prometheus", "dim")]),
      el("td", {}, [badge(native && businessCheckState(item) === "no_data" && !item.last_at && item.enabled ? "等待首次检查" : status.label, status.cls)]),
      el("td", {}, [recent]),
      el("td", {}, native ? [nativeCheckActions(item)] : [promCheckActions(item)]),
    ]));
  });
  box.appendChild(el("div", { class: "monitor-business-table" }, [table]));
}

async function renderMonitor() {
  const body = $("monitor-body"), business = $("monitor-business");
  if (!body) return;
  const version = ++monitorState.requestVersion;
  body.innerHTML = '<p class="muted small">加载资源中…</p>';
  if (business) business.innerHTML = '<p class="muted small">加载业务状态中…</p>';
  // Every response belongs to one refresh. Old host/range requests must never replace newer state.
  const hostsRes = await api("/api/monitor/hosts").catch(() => ({ ok: false }));
  if (version !== monitorState.requestVersion) return;
  monitorState.hosts = hostsRes.ok ? hostsRes.hosts || [] : (state.assets || []).map((asset) => ({ asset_id: asset.id, display_name: asset.display_name }));
  if (!monitorState.hosts.some((host) => host.asset_id === monitorState.host)) monitorState.host = (monitorState.hosts[0] || {}).asset_id || "";
  const host = monitorState.host, range = monitorState.range;
  const current = () => version === monitorState.requestVersion && monitorState.host === host && monitorState.range === range;
  renderMonitorHostControls();
  syncChecksAsset();
  syncMonitorOnboarding(host, false);
  if (!host) {
    body.innerHTML = '<p class="muted small">没有可查看的主机</p>';
    if (business) business.innerHTML = '<p class="muted small">添加主机后可以查看业务状态。</p>';
    return;
  }
  await Promise.all([
    api(`/api/monitor/host/${encodeURIComponent(host)}?range=${encodeURIComponent(range)}`).catch(() => ({ ok: false })).then((res) => {
      if (!current()) return;
      if (res.ok && res.health) {
        monitorState.hosts = monitorState.hosts.map((item) => item.asset_id === host
          ? { ...item, health: res.health, state: res.health.state || item.state } : item);
        renderMonitorHostControls();
      }
      renderMonitorMetrics(body, res, range);
      // 无数据 / 接口失败 都应露出接入入口，不得因 403/502 藏掉
      syncMonitorOnboarding(host, !res.ok || !monitorHasCurrentMetrics(res));
    }),
    (async () => {
      const [res] = await Promise.all([
        api(`/api/monitor/business/${encodeURIComponent(host)}`).catch(() => ({ ok: false })),
        ensureCheckForm("checks").catch(() => null),
      ]);
      if (current()) renderMonitorBusiness(res, host);
    })(),
  ]);
}

function stopMonitorAuto() {
  if (monitorState.autoTimer) {
    clearInterval(monitorState.autoTimer);
    monitorState.autoTimer = null;
    const b = $("monitor-auto");
    if (b) { b.textContent = "自动刷新 30s"; b.classList.remove("active-toggle"); b.setAttribute("aria-pressed", "false"); }
  }
}

on("monitor-refresh", "click", () => renderMonitor());
on("monitor-auto", "click", () => {
  if (monitorState.autoTimer) { stopMonitorAuto(); return; }
  monitorState.autoTimer = setInterval(() => {
    if (state.tab === "monitor" && state.monitorSub === "metrics") renderMonitor();
  }, 30000);
  const b = $("monitor-auto");
  if (b) { b.textContent = "停止自动刷新"; b.classList.add("active-toggle"); b.setAttribute("aria-pressed", "true"); }
});
on("monitor-host", "change", (e) => {
  selectMonitorHost(e.target.value);
});
on("monitor-configure", "click", () => {
  setMonitorSub("checks");
  syncChecksAsset();
  renderChecks();
});
on("monitor-range", "change", (e) => {
  monitorState.range = e.target.value;
  renderMonitor();
});

/* ---- 通知渠道 ---- */
const notifyKindGuides = {};
let notifyPlatforms = [];

function renderNotifyGuide(kind) {
  const root = $("notify-guide");
  if (!root) return;
  const g = notifyKindGuides[kind];
  root.innerHTML = "";
  if (!g) {
    root.classList.add("hidden");
    return;
  }
  root.classList.remove("hidden");
  const head = el("h3", {}, [
    el("span", { text: g.title || "" }),
    el("span", { class: "guide-tag", text: "接入说明" }),
  ]);
  root.appendChild(head);
  if (g.summary) root.appendChild(el("p", { class: "summary", text: g.summary }));
  if (g.steps && g.steps.length) {
    const ol = el("ol", {});
    g.steps.forEach((s) => ol.appendChild(el("li", { text: s })));
    root.appendChild(ol);
  }
  if (g.notes && g.notes.length) {
    const notes = el("div", { class: "notes" }, [el("strong", { text: "注意" })]);
    const ul = el("ul", {});
    g.notes.forEach((n) => ul.appendChild(el("li", { text: n })));
    notes.appendChild(ul);
    root.appendChild(notes);
  }
  if (g.docs && g.docs.length) {
    const docs = el("div", { class: "docs" });
    docs.appendChild(document.createTextNode("官方文档："));
    g.docs.forEach((d) => {
      const a = el("a", { href: d.url, target: "_blank", rel: "noopener noreferrer", text: d.title || d.url });
      docs.appendChild(a);
    });
    root.appendChild(docs);
  }
}

async function loadNotifyKinds() {
  if (Object.keys(notifyKindGuides).length && notifyPlatforms.length) return;
  try {
    const [kres, pres] = await Promise.all([
      api("/api/notify/kinds"),
      api("/api/notify/platforms"),
    ]);
    if (kres.ok && kres.kinds) {
      kres.kinds.forEach((k) => { notifyKindGuides[k.kind] = k; });
    }
    if (pres.ok && pres.platforms) {
      notifyPlatforms = pres.platforms;
    }
  } catch (_) { /* 指引加载失败不阻塞配置 */ }
}

function currentNotifyKind() {
  return ($("notify-method") || {}).value || "qq";
}

function fillNotifyMethods() {
  const pid = ($("notify-platform") || {}).value || "qq";
  const plat = notifyPlatforms.find((p) => p.id === pid);
  const methods = (plat && plat.methods) || [];
  const sel = $("notify-method");
  if (!sel) return;
  sel.innerHTML = "";
  methods.forEach((m) => {
    const op = document.createElement("option");
    op.value = m.kind;
    op.textContent = m.label;
    sel.appendChild(op);
  });
  if (methods.length) sel.value = methods[0].kind;
}

function toggleNotifyKind() {
  const kind = currentNotifyKind();
  const show = (id, on) => {
    const n = $(id);
    if (n) n.classList.toggle("hidden", !on);
  };
  show("notify-qq-wrap", kind === "qq");
  show("notify-wecom-wrap", kind === "wecom");
  show("notify-aibot-wrap", kind === "wecom_aibot");
  show("notify-hook-wrap", kind === "webhook");
  renderNotifyGuide(kind);
}

async function renderNotify() {
  if (state.notifySub === "outbox") await loadNotifyOutbox();
}

async function loadAibotStatus() {
  try {
    const res = await api("/api/notify/aibot/status");
    if (res.ok) state.aibotStatus = res.status || {};
  } catch (_) {
    state.aibotStatus = {};
  }
}

/** 已发现的推送目标：勾选保存 + 手动添加 */
async function openAibotTargets(ch) {
  const res = await api("/api/notify/aibot/targets?channel_id=" + encodeURIComponent(ch.id));
  const discovered = (res.ok && res.targets) || [];
  const selected = new Set((res.ok && res.selected) || ((ch.config && ch.config.targets) || []));
  const wrap = el("div", {});
  wrap.appendChild(el("p", {
    class: "muted small",
    text: "连接成功后，在企业微信群内 @机器人 发送一条消息，该群会出现在下面。勾选后点保存；也可手动补充 chatid/userid。",
  }));
  const list = el("div", { style: "max-height:280px;overflow:auto;margin:10px 0" });
  const manual = el("input", {
    placeholder: "手动添加：chatid 或 userid，逗号分隔",
    style: "width:100%;margin:8px 0;padding:8px;border-radius:8px;border:1px solid var(--line);background:rgba(255,255,255,.04);color:var(--ink)",
  });
  const boxes = [];
  function addRow(tid, label, checked) {
    const row = el("label", {
      style: "display:flex;align-items:center;gap:8px;padding:6px 4px;cursor:pointer",
    });
    const cb = el("input", { type: "checkbox" });
    cb.checked = !!checked;
    boxes.push({ tid, cb });
    row.appendChild(cb);
    row.appendChild(el("span", { text: label, style: "font-size:13px" }));
    list.appendChild(row);
  }
  if (!discovered.length) {
    list.appendChild(el("p", {
      class: "muted small",
      text: "暂未发现会话。请确认长连接已认证，并在群里 @机器人 发一条消息。",
    }));
  }
  discovered.forEach((t) => {
    const label = `[${t.kind_label || t.chattype || "?"}] ${t.target_id}` +
      (t.userid && t.chattype === "group" ? ` · 最近 ${t.userid}` : "");
    addRow(t.target_id, label, selected.has(t.target_id));
  });
  // 已保存但不在发现列表里的
  selected.forEach((tid) => {
    if (!discovered.some((t) => t.target_id === tid)) {
      addRow(tid, `[已保存] ${tid}`, true);
    }
  });
  wrap.appendChild(list);
  wrap.appendChild(manual);
  wrap.appendChild(el("p", {
    class: "muted small",
    id: "aibot-targets-msg",
    text: `当前已选 ${selected.size} 个目标`,
  }));
  showModal("推送目标 · " + ch.name, [wrap]);
  const actions = $("modal") && $("modal").querySelector(".modal-actions");
  if (!actions) return;
  actions.querySelectorAll(".btn-trust").forEach((b) => b.remove());
  const saveBtn = el("button", { class: "btn primary btn-trust", text: "保存目标" });
  saveBtn.addEventListener("click", async () => {
    const picked = boxes.filter((x) => x.cb.checked).map((x) => x.tid);
    const extra = (manual.value || "").split(/[\s,;，；]+/).filter(Boolean);
    const all = [...new Set([...picked, ...extra])];
    const r = await api("/api/notify/aibot/targets", {
      method: "POST",
      body: JSON.stringify({ id: ch.id, targets: all }),
    });
    const msg = document.getElementById("aibot-targets-msg");
    if (msg) msg.textContent = r.ok ? `已保存 ${all.length} 个目标` : (r.error || "保存失败");
    if (r.ok) {
      loadNotifyChannels();
      setTimeout(() => {
        $("modal").classList.add("hidden");
        setTabHash(state.tab, "");
      }, 600);
    }
  });
  actions.insertBefore(saveBtn, actions.firstChild);
}

async function openAibotAdmins(ch) {
  const res = await api("/api/notify/aibot/admins?channel_id=" + encodeURIComponent(ch.id));
  if (!res.ok) { alert(res.detail || "管理员配置暂时无法读取"); return; }
  const selected = new Set(res.selected || []);
  const candidates = [...new Set([...(res.users || []), ...selected])];
  const wrap = el("div");
  wrap.appendChild(el("p", { class: "muted small", text: "可选配置：勾选成员 UserID，或手动填写。名单仅对本消息渠道有效；留空不授予管理员资格。" }));
  wrap.appendChild(el("p", { class: "muted small", text: "管理员可管理通知与受控操作，命令执行使用会话选定的 SSH 账号。请填写成员 UserID，群会话 ID 不能代表成员身份。" }));
  const choices = candidates.map((userId) => {
    const check = el("input", { type: "checkbox" });
    check.checked = selected.has(userId);
    wrap.appendChild(el("label", { style: "display:flex;gap:8px;padding:6px 0" }, [check, el("span", { text: userId })]));
    return { userId, check };
  });
  if (!candidates.length) wrap.appendChild(el("p", { class: "muted small", text: "尚未收到成员消息，可直接手动填写 UserID。" }));
  const manual = el("input", { placeholder: "手动添加成员 UserID，逗号分隔", style: "width:100%;margin:10px 0" });
  wrap.appendChild(manual);
  const status = el("p", { class: "muted small" });
  wrap.appendChild(status);
  let saving = false;
  const save = el("button", { class: "btn primary", text: "保存管理员", onclick: async () => {
    if (saving) return;
    const picked = choices.filter((item) => item.check.checked).map((item) => item.userId);
    const extra = (manual.value || "").split(/[\s,;，；]+/).filter(Boolean);
    saving = true; save.disabled = true;
    try {
      const result = await api("/api/notify/aibot/admins", {
        method: "POST", body: JSON.stringify({ id: ch.id, admin_user_ids: [...new Set([...picked, ...extra])] }),
      });
      status.textContent = result.ok ? "管理员配置已保存" : (result.detail || "保存失败");
      if (result.ok) {
        $("modal").classList.add("hidden");
        loadNotifyChannels();
      }
    } catch (_) { status.textContent = "保存失败，请稍后重试"; }
    finally { saving = false; save.disabled = false; }
  } });
  wrap.appendChild(save);
  showModal("管理员 · " + ch.name, [wrap]);
}

async function loadNotifyChannels(options = {}) {
  const active = typeof options.active === "function" ? options.active : () => true;
  const request = (loadNotifyChannels.request || 0) + 1;
  loadNotifyChannels.request = request;
  const root = $("notify-list");
  if (!root || !active()) return;
  root.innerHTML = '<p class="muted small">加载中…</p>';
  const res = await api("/api/notify/channels").catch(() => ({ ok: false, error: "通知渠道暂时无法加载，请重试。" }));
  if (!active() || request !== loadNotifyChannels.request || $("notify-list") !== root) return;
  if (!res.ok) {
    root.innerHTML = "";
    root.appendChild(el("p", { class: "error", text: res.error || "加载失败" }));
    return;
  }
  root.innerHTML = "";
  const chans = res.channels || [];
  const count = $("notify-channel-count"); if (count) count.textContent = String(chans.length);
  if (!chans.length) {
    const editor = $("notify-editor-panel"); if (editor) editor.open = true;
    root.appendChild(el("p", {
      class: "muted small",
      text: "还没有通知渠道。展开「添加通知渠道」开始配置。",
    }));
    return;
  }
  chans.forEach((ch) => {
    const row = el("div", { class: "notify-row" });
    row.appendChild(el("button", {
      class: "switch " + (ch.enabled ? "on" : ""),
      title: ch.enabled ? "点击停用（不影响连接健康显示）" : "点击启用",
      onclick: async () => {
        const r = await api("/api/notify/channels/enabled", {
          method: "POST",
          body: JSON.stringify({ id: ch.id, enabled: !ch.enabled }),
        });
        if (r.ok) loadNotifyChannels();
        else alert(r.error || "操作失败");
      },
    }));
    row.appendChild(el("div", { class: "name", text: ch.name }));
    const metaBits = [ch.kind_label || ch.kind];
    // 健康与启用分离：独立徽章
    const health = ch.health || {};
    if (health.label) {
      metaBits.push("连接：" + health.label);
    }
    if (ch.kind === "qq" && ch.config && ch.config.target) metaBits.push(ch.config.target);
    if (ch.kind === "wecom") {
      const masked = (ch.config && (ch.config.webhook_masked || ch.config.url)) || "";
      metaBits.push(masked || "（未配置 Webhook）");
    }
    if (ch.kind === "wecom_aibot") {
      const c = ch.config || {};
      metaBits.push(c.bot_id_masked || "BotID ****");
      const tgts = c.targets || [];
      metaBits.push(tgts.length ? "推送目标 " + tgts.length + " 个" : "推送目标未配置（可自动发现）");
      const st = (state.aibotStatus || {})[ch.id];
      if (st) {
        metaBits.push(st.authenticated ? "长连接已认证" : (st.connected ? "已连接未认证" : "未连接 " + (st.state || "")));
        if (st.error) metaBits.push("错误: " + st.error);
      }
    }
    if (ch.kind === "webhook" && ch.config && ch.config.url) metaBits.push(ch.config.url);
    if (ch.has_secret) metaBits.push("含加密凭据");
    if (ch.last_test_at) {
      metaBits.push(ch.last_test_ok ? "测试通过" : "测试失败: " + (ch.last_test_error || ""));
    }
    row.appendChild(el("div", { class: "meta", text: metaBits.join(" · ") }));
    const ops = el("div", { class: "ops" });
    ops.appendChild(el("button", {
      class: "btn small",
      text: "发送测试",
      onclick: async () => {
        const r = await api("/api/notify/channels/test", {
          method: "POST",
          body: JSON.stringify({ id: ch.id }),
        });
        const box = $("notify-msg");
        if (r.ok && r.result) {
          const res = r.result.results || [{ target: "", ok: r.result.ok, error: r.result.error }];
          if (r.result.need_targets) {
            if (box) box.textContent = r.result.error || "未配置推送目标";
            openAibotTargets(ch);
          } else {
            const parts = res.map((x) => (x.ok ? "✓" : "✗") + (x.target || "默认") + (x.error ? " " + x.error : ""));
            if (box) box.textContent = (r.result.ok ? "测试消息已发送 " : "测试未全部成功 ") + parts.join(" | ");
          }
        } else {
          if (box) box.textContent = r.error || "测试失败";
        }
        loadNotifyChannels();
      },
    }));
    if (ch.kind === "qq") {
      ops.appendChild(el("button", {
        class: "btn small",
        text: "改目标",
        onclick: () => {
          const t = prompt("QQ 目标（user:123 / group:456）", (ch.config && ch.config.target) || "");
          if (t === null) return;
          api("/api/notify/channels/update", {
            method: "POST",
            body: JSON.stringify({ id: ch.id, config: { target: t.trim() } }),
          }).then((r) => {
            if (r.ok) loadNotifyChannels();
            else alert(r.detail || r.error || "保存失败");
          });
        },
      }));
    }
    if (ch.kind === "wecom") {
      ops.appendChild(el("button", {
        class: "btn small",
        text: "改 Webhook",
        onclick: () => {
          const url = prompt(
            "企业微信 Webhook 地址（完整 URL，含 key）\n留空取消；输入 - 清除现有地址",
            ""
          );
          if (url === null || url === "") return;
          const body = { id: ch.id, config: {} };
          if (url === "-") body.clear_secret = true;
          else body.config = { url: url.trim() };
          api("/api/notify/channels/update", { method: "POST", body: JSON.stringify(body) })
            .then((r) => {
              if (r.ok) loadNotifyChannels();
              else alert(r.detail || r.error || "保存失败");
            });
        },
      }));
      ops.appendChild(el("button", {
        class: "btn small ghost",
        text: "接入说明",
        onclick: () => renderNotifyGuide("wecom"),
      }));
    }
    if (ch.kind === "wecom_aibot") {
      ops.appendChild(el("button", {
        class: "btn small", text: "管理员（可选）", onclick: () => openAibotAdmins(ch),
      }));
      ops.appendChild(el("button", {
        class: "btn small primary",
        text: "推送目标",
        onclick: () => openAibotTargets(ch),
      }));
      ops.appendChild(el("button", {
        class: "btn small",
        text: "接入说明",
        onclick: () => renderNotifyGuide("wecom_aibot"),
      }));
    }
    if (ch.kind === "webhook") {
      ops.appendChild(el("button", {
        class: "btn small",
        text: "编辑",
        onclick: () => {
          const url = prompt("Webhook URL", (ch.config && ch.config.url) || "");
          if (url === null) return;
          const token = prompt("密钥 Token（留空则不修改；输入 - 清除）", "");
          if (token === null) return;
          const body = { id: ch.id, config: { url: url.trim() } };
          if (token === "-") body.clear_secret = true;
          else if (token.trim()) body.secret = { token: token.trim() };
          api("/api/notify/channels/update", { method: "POST", body: JSON.stringify(body) })
            .then((r) => {
              if (r.ok) loadNotifyChannels();
              else alert(r.detail || r.error || "保存失败");
            });
        },
      }));
    }
    ops.appendChild(el("button", {
      class: "btn small danger",
      text: "删除",
      onclick: async () => {
        if (!confirm("删除渠道「" + ch.name + "」？")) return;
        const r = await api("/api/notify/channels/delete", {
          method: "POST",
          body: JSON.stringify({ id: ch.id }),
        });
        if (r.ok) loadNotifyChannels();
        else alert(r.error || "删除失败");
      },
    }));
    row.appendChild(ops);
    root.appendChild(row);
  });
}

async function loadNotifyOutbox() {
  const root = $("notify-outbox");
  if (!root) return;
  const st = ($("notify-outbox-state") || {}).value || "";
  root.innerHTML = '<p class="muted small">加载中…</p>';
  const res = await api("/api/notify/outbox?state=" + encodeURIComponent(st) + "&limit=50");
  if (!res.ok) {
    root.innerHTML = "";
    root.appendChild(el("p", { class: "error", text: res.error || "加载失败" }));
    return;
  }
  const rows = res.outbox || [];
  root.innerHTML = "";
  if (!rows.length) {
    root.appendChild(emptyState("暂无发送记录", "通知渠道发出的消息会记录在这里。"));
    return;
  }
  const table = el("table", {});
  table.appendChild(el("tr", {}, [
    el("th", { text: "时间" }),
    el("th", { text: "渠道" }),
    el("th", { text: "状态" }),
    el("th", { text: "内容" }),
    el("th", { text: "错误" }),
    el("th", { text: "" }),
  ]));
  rows.forEach((r) => {
    const stMap = { pending: ["待发送", "warn"], sent: ["已发送", "ok"], failed: ["失败", "bad"] };
    const [stTxt, stCls] = stMap[r.state] || [r.state, "dim"];
    const chLabel = r.channel_id ? (r.channel + (r.target ? " → " + r.target : "")) : (r.channel || "qq");
    const tr = el("tr", {}, [
      el("td", { class: "small muted", text: fmtTime(r.created_at) }),
      el("td", { class: "small", text: chLabel }),
      el("td", {}, [badge(stTxt, stCls)]),
      el("td", { class: "small", text: ellipsize(r.body, 80), title: String(r.body || "") }),
      el("td", { class: "small muted", text: r.last_error || "" }),
      el("td", {}, r.state === "failed" ? [el("button", {
        class: "btn small",
        text: "重试",
        onclick: async () => {
          const rr = await api("/api/notifications/retry", {
            method: "POST",
            body: JSON.stringify({ id: r.id }),
          });
          if (rr.ok) loadNotifyOutbox();
        },
      })] : []),
    ]);
    table.appendChild(tr);
  });
  root.appendChild(table);
}

on("notify-platform", "change", () => {
  fillNotifyMethods();
  toggleNotifyKind();
});
on("notify-method", "change", toggleNotifyKind);

function notifyMsg(t) {
  const box = $("notify-msg");
  if (box) box.textContent = t || "";
}

async function notifyCreate(payload) {
  if (typeof settingsNotificationSaving === "function" && !settingsNotificationSaving(true)) return { ok: false };
  try {
    const r = await api("/api/notify/channels", { method: "POST", body: JSON.stringify(payload) });
    notifyMsg(r.ok ? "已添加，可点「发送测试」验证" : (r.detail || r.error || "添加失败"));
    if (r.ok) {
      ($("notify-name") || {}).value = "";
      if (typeof settingsNotificationSaved === "function") settingsNotificationSaved();
      loadNotifyChannels();
    }
    return r;
  } finally { if (typeof settingsNotificationSaving === "function") settingsNotificationSaving(false); }
}

on("notify-add-btn", "click", async () => {
  const name = (($("notify-name") || {}).value || "").trim();
  if (!name) return notifyMsg("请填写名称");
  const target = (($("notify-qq-target") || {}).value || "").trim();
  const created = await notifyCreate({
    name, kind: "qq", config: { target }, secret: {}, enabled: true,
  });
  if (created.ok) {
    ($("notify-qq-target") || {}).value = "";
  }
});

on("notify-add-btn-wecom", "click", async () => {
  const name = (($("notify-name") || {}).value || "").trim();
  if (!name) return notifyMsg("请填写名称");
  const url = (($("notify-wecom-url") || {}).value || "").trim();
  if (!url) {
    notifyMsg("请填写企业微信 Webhook 地址（见下方接入说明）");
    renderNotifyGuide("wecom");
    return;
  }
  const created = await notifyCreate({
    name, kind: "wecom",
    config: { url }, secret: { webhook_url: url }, enabled: true,
  });
  if (created.ok) {
    ($("notify-wecom-url") || {}).value = "";
  }
});

on("notify-add-btn-aibot", "click", async () => {
  const name = (($("notify-name") || {}).value || "").trim();
  if (!name) return notifyMsg("请填写名称");
  const botId = (($("notify-aibot-botid") || {}).value || "").trim();
  const secret = (($("notify-aibot-secret") || {}).value || "").trim();
  const wsUrl = (($("notify-aibot-wsurl") || {}).value || "").trim();
  const targetsRaw = (($("notify-aibot-targets") || {}).value || "").trim();
  const targets = targetsRaw.split(/[\s,;，；]+/).filter(Boolean);
  if (!botId || !secret) {
    notifyMsg("请填写 Bot ID 与 Secret");
    renderNotifyGuide("wecom_aibot");
    return;
  }
  // 推送目标可为空：连接后从群消息自动发现
  const created = await notifyCreate({
    name, kind: "wecom_aibot",
    config: { bot_id: botId, targets, ws_url: wsUrl },
    secret: { bot_id: botId, secret },
    enabled: true,
  });
  if (created.ok) {
    ($("notify-aibot-botid") || {}).value = "";
    ($("notify-aibot-secret") || {}).value = "";
    ($("notify-aibot-targets") || {}).value = "";
  }
});

on("notify-add-btn-hook", "click", async () => {
  const name = (($("notify-name") || {}).value || "").trim();
  if (!name) return notifyMsg("请填写名称");
  const url = (($("notify-hook-url") || {}).value || "").trim();
  if (!url) return notifyMsg("请填写 URL");
  const secret = {};
  const token = (($("notify-hook-token") || {}).value || "").trim();
  if (token) secret.token = token;
  const config = { url, method: "POST", content_type: "application/json" };
  const hdr = (($("notify-hook-headers") || {}).value || "").trim();
  if (hdr) {
    try { config.headers = JSON.parse(hdr); }
    catch (e) { return notifyMsg("自定义头不是合法 JSON"); }
  }
  const created = await notifyCreate({ name, kind: "webhook", config, secret, enabled: true });
  if (created.ok) {
    ($("notify-hook-url") || {}).value = "";
    ($("notify-hook-token") || {}).value = "";
    ($("notify-hook-headers") || {}).value = "";
  }
});
on("notify-outbox-refresh", "click", () => loadNotifyOutbox());
on("notify-outbox-state", "change", () => loadNotifyOutbox());
on("notify-outbox-retry", "click", async () => {
  const r = await api("/api/notifications/retry", { method: "POST", body: JSON.stringify({}) });
  const msg = $("notify-msg");
  if (msg) msg.textContent = r.ok ? `已重试 ${r.retried} 条` : (r.error || "重试失败");
  loadNotifyOutbox();
});

/* ---- 消息记录 ---- */
const msgState = { offset: 0, limit: 50, total: 0 };

function msgDirBadge(d) {
  return d === "in" ? badge("入站", "dim") : badge("出站", "ok");
}

function msgStateBadge(s) {
  const map = {
    received: ["已接收", "dim"],
    processed: ["已处理", "ok"],
    ignored: ["已忽略", "dim"],
    failed: ["处理/发送失败", "bad"],
    pending: ["待发送", "warn"],
    sent: ["发送成功", "ok"],
    unknown: ["结果未知", "warn"],
  };
  const [t, c] = map[s] || [s, "dim"];
  return badge(t, c);
}

function msgLocalToTs(v) {
  if (!v) return null;
  const t = new Date(v).getTime();
  return isNaN(t) ? null : t / 1000;
}

async function renderMessages() {
  const root = $("msg-list");
  if (!root) return;
  root.innerHTML = '<p class="muted small">加载中…</p>';
  const params = new URLSearchParams();
  const platform = ($("msg-platform") || {}).value || "";
  const direction = ($("msg-direction") || {}).value || "";
  const st = ($("msg-state") || {}).value || "";
  const q = (($("msg-q") || {}).value || "").trim();
  const start = msgLocalToTs(($("msg-start") || {}).value);
  const end = msgLocalToTs(($("msg-end") || {}).value);
  if (platform) params.set("platform", platform);
  if (direction) params.set("direction", direction);
  if (st) params.set("state", st);
  if (q) params.set("q", q);
  if (start) params.set("start", String(start));
  if (end) params.set("end", String(end));
  params.set("limit", String(msgState.limit));
  params.set("offset", String(msgState.offset));
  const res = await api("/api/messages?" + params.toString());
  if (!res.ok) {
    root.innerHTML = "";
    root.appendChild(el("p", { class: "error", text: res.error || "加载失败" }));
    return;
  }
  msgState.total = res.total || 0;
  const items = res.items || [];
  root.innerHTML = "";
  if (!items.length) {
    root.appendChild(emptyState("没有符合条件的消息", "调整平台/方向/状态或时间范围后重试。"));
  } else {
    const table = el("table", {});
    table.appendChild(el("tr", {}, [
      el("th", { text: "时间" }),
      el("th", { text: "平台" }),
      el("th", { text: "渠道" }),
      el("th", { text: "方向" }),
      el("th", { text: "发送者" }),
      el("th", { text: "目标" }),
      el("th", { text: "内容" }),
      el("th", { text: "状态" }),
    ]));
    items.forEach((m) => {
      const tr = el("tr", {
        style: "cursor:pointer",
        onclick: () => openMessageDetail(m),
      }, [
        el("td", { class: "small muted", text: fmtTime(m.at) }),
        el("td", { class: "small", text: m.platform || "-" }),
        el("td", { class: "small", text: m.channel_name || m.channel_kind || m.channel_id || "-" }),
        el("td", {}, [msgDirBadge(m.direction)]),
        el("td", { class: "small", text: m.sender || "-" }),
        el("td", { class: "small", text: m.target || "-" }),
        el("td", { class: "small", text: ellipsize(m.body, 60), title: String(m.body || "") }),
        el("td", {}, [msgStateBadge(m.state)]),
      ]);
      table.appendChild(tr);
    });
    root.appendChild(table);
  }
  const page = $("msg-page");
  if (page) {
    const from = msgState.total ? msgState.offset + 1 : 0;
    const to = Math.min(msgState.offset + msgState.limit, msgState.total);
    page.textContent = `共 ${msgState.total} 条 · ${from}-${to}`;
  }
}

function openMessageDetail(m) {
  const box = el("div", {});
  const kv = (k, v) => el("p", {
    class: "small",
    style: "margin:4px 0",
  }, [el("strong", { text: k + "： " }), document.createTextNode(String(v == null ? "" : v))]);
  box.appendChild(kv("时间", fmtTime(m.at)));
  box.appendChild(kv("平台", m.platform || "-"));
  box.appendChild(kv("渠道", (m.channel_name || "") + (m.channel_id ? " (" + m.channel_id + ")" : "")));
  box.appendChild(kv("方向", m.direction === "in" ? "入站" : "出站"));
  box.appendChild(kv("发送者", m.sender || "-"));
  box.appendChild(kv("接收目标", m.target || "-"));
  box.appendChild(kv("状态", m.state || "-"));
  if (m.error) box.appendChild(kv("失败原因", m.error));
  if (m.direction === "in") {
    box.appendChild(kv("是否回复", m.replied ? "是" : "否"));
    if (m.reply_log_id) box.appendChild(kv("回复消息 ID", m.reply_log_id));
  }
  box.appendChild(el("pre", {
    style: "margin-top:10px;padding:10px;background:rgba(255,255,255,.05);border-radius:8px;white-space:pre-wrap;word-break:break-all;max-height:240px;overflow:auto;font-size:12px",
    text: m.body || "（空）",
  }));
  if (m.detail && Object.keys(m.detail).length) {
    box.appendChild(el("p", {
      class: "muted small",
      style: "margin-top:8px",
      text: "详情: " + JSON.stringify(m.detail),
    }));
  }
  if (m.outbox_id) box.appendChild(kv("Outbox ID", m.outbox_id));
  showModal("消息详情 · " + (m.id || "").slice(0, 16), [box]);
  // 拉取关联回复
  if (m.id) {
    api("/api/messages/" + encodeURIComponent(m.id)).then((r) => {
      if (!r.ok || !r.related || !r.related.length) return;
      const rel = el("div", { style: "margin-top:12px" });
      rel.appendChild(el("p", { class: "muted small", text: "关联回复：" }));
      r.related.forEach((x) => {
        rel.appendChild(el("p", {
          class: "small",
          style: "margin:4px 0;padding:6px 8px;background:rgba(255,255,255,.04);border-radius:6px",
          text: `${fmtTime(x.at)} [${x.state}] ${ellipsize(x.body, 120)}`,
        }));
      });
      $("modal-body").appendChild(rel);
    });
  }
}

on("msg-search", "click", () => {
  msgState.offset = 0;
  renderMessages();
});
on("msg-prev", "click", () => {
  msgState.offset = Math.max(0, msgState.offset - msgState.limit);
  renderMessages();
});
on("msg-next", "click", () => {
  if (msgState.offset + msgState.limit < msgState.total) {
    msgState.offset += msgState.limit;
    renderMessages();
  }
});
on("msg-q", "keydown", (e) => {
  if (e.key === "Enter") {
    msgState.offset = 0;
    renderMessages();
  }
});

/* ---- Prometheus 配置管理 ---- */
const pcState = { overview: null, config: null, targets: null, rules: null };

function pcBadge(text, cls) {
  return el("span", { class: "badge " + (cls || "dim"), text: String(text || "") });
}

function pcSetStatus(msg, cls) {
  const n = $("promconfig-status");
  if (!n) return;
  n.textContent = msg || "";
  n.className = "muted small" + (cls ? " " + cls : "");
}

async function renderPromConfig() {
  pcSetStatus("加载中…");
  const [ov, cfg, tg, rules] = await Promise.all([
    api("/api/promconfig/overview").catch((e) => ({ ok: false, error: String(e) })),
    api("/api/promconfig/config").catch((e) => ({ ok: false, error: String(e) })),
    api("/api/promconfig/targets").catch((e) => ({ ok: false, error: String(e) })),
    api("/api/promconfig/rules").catch((e) => ({ ok: false, error: String(e) })),
  ]);
  pcState.overview = ov;
  pcState.config = cfg;
  pcState.targets = tg;
  pcState.rules = rules;

  const raw = $("promconfig-raw");
  if (raw) raw.textContent = (cfg && cfg.raw) || (cfg && cfg.error ? String(cfg.error) : "（无配置）");

  renderPcTargets();
  renderPcRules();
  await renderPcNodeExporter();
  const live = (ov && ov.live) || {};
  const msg = ov && ov.ok
    ? `目标 ${live.targets_total || 0} · 正常 ${live.targets_up || 0}` + (live.targets_down ? ` · 异常 ${live.targets_down}` : "")
    : "加载失败";
  pcSetStatus(msg, ov && ov.ok ? "" : "error");
}

function pcAddr(x) {
  if (x == null) return "-";
  if (typeof x === "string") return x;
  if (typeof x === "object") {
    if (x.address) return pcAddr(x.address);
    // YAML 误解析成 map 的 host:port / url：拼回可读形式
    const keys = Object.keys(x);
    if (keys.length === 1) {
      const k = keys[0];
      const v = x[k];
      if (/^https?$/.test(k) && typeof v === "string") return k + ":" + v;
      return k + ":" + v;
    }
    return keys.map((k) => k + "=" + x[k]).join(",");
  }
  return String(x);
}

function pcShortErr(s) {
  if (!s) return "";
  return ellipsize(String(s).replace(/^Get\s+"/, "").replace(/":.*/, ""), 48);
}

function renderPcTargets() {
  const box = $("promconfig-targets");
  if (!box) return;
  box.innerHTML = "";
  const t = pcState.targets;
  if (!t || !t.ok) {
    box.appendChild(el("p", { class: "error", text: "加载失败: " + ((t && t.error) || "") }));
    return;
  }
  const liveKey = new Map();
  (t.live_targets || []).forEach((lt) => {
    const addr =
      (lt.labels && (lt.labels.instance || lt.labels.address)) ||
      (lt.scrapeUrl || "").replace(/^https?:\/\//, "").replace(/\/metrics$/, "");
    liveKey.set(pcAddr(addr), lt);
  });
  const rows = [];
  (t.file_sd_targets || []).forEach((row) => rows.push({ ...row, managed: true, via: "托管" }));
  (t.config_targets || []).forEach((row) => {
    if (row.via === "file_sd_configs") return;
    rows.push({ ...row, managed: false, via: row.job || "配置" });
  });
  if (!rows.length) {
    box.appendChild(el("p", { class: "muted small", text: "暂无目标。填地址点「添加」。" }));
    return;
  }
  rows.forEach((row) => {
    const addr = pcAddr(row.address);
    const lt = liveKey.get(addr);
    const up = lt && lt.health === "up";
    const name = (row.labels && (row.labels.name || row.labels.asset || row.labels.service)) || row.via || "";
    const line = el("div", {
      style: "display:flex;align-items:center;gap:10px;padding:10px 0;border-bottom:1px solid rgba(255,255,255,.06)",
    }, [
      el("span", { class: "badge " + (up ? "ok" : lt ? "bad" : "dim"), text: up ? "正常" : lt ? "异常" : "—" }),
      el("strong", { class: "small", text: addr }),
      el("span", { class: "muted small", text: name }),
      el("span", { class: "muted small", style: "margin-left:auto", text: lt ? pcShortErr(lt.lastError) : "" }),
    ]);
    if (row.managed) {
      line.appendChild(el("button", {
        class: "btn ghost small",
        text: "移除",
        onclick: async () => {
          if (!confirm("移除 " + addr + "？")) return;
          const r = await api("/api/promconfig/targets/delete", {
            method: "POST",
            body: JSON.stringify({ address: addr, file: row.file }),
          });
          if (!r.ok) alert("失败: " + (r.error || r.detail || ""));
          renderPromConfig();
        },
      }));
    } else {
      line.appendChild(el("span", { class: "muted small", text: "配置内" }));
    }
    box.appendChild(line);
  });
}

function renderPcRules() {
  const box = $("promconfig-rules");
  const tplBox = $("promconfig-templates");
  if (!box || !tplBox) return;
  box.innerHTML = "";
  tplBox.innerHTML = "";
  const r = pcState.rules;
  if (!r || !r.ok) {
    box.appendChild(el("p", { class: "error", text: "加载失败: " + ((r && r.error) || "") }));
    return;
  }
  // 模板：一行一条，开关 + 阈值
  const thrHint = {
    cpu_high: "80",
    mem_high: "85",
    disk_high: "85",
    load_high: "2",
    host_down: "",
  };
  (r.templates || []).forEach((tp) => {
    const needThr = tp.id !== "host_down";
    const thr = el("input", {
      placeholder: thrHint[tp.id] || "阈值",
      style: "width:72px",
      title: needThr ? "不填用默认" : "无需阈值",
    });
    if (!needThr) thr.classList.add("hidden");
    const on = el("button", {
      class: "btn primary small",
      text: "启用",
      onclick: async () => {
        const body = { template_id: tp.id, enabled: true };
        if (needThr && thr.value) body.threshold = Number(thr.value);
        const res = await api("/api/promconfig/rules/template", { method: "POST", body: JSON.stringify(body) });
        if (!res.ok) alert("失败: " + (res.error || res.detail || ""));
        renderPromConfig();
      },
    });
    const off = el("button", {
      class: "btn ghost small",
      text: "停用",
      onclick: async () => {
        await api("/api/promconfig/rules/template", {
          method: "POST",
          body: JSON.stringify({ template_id: tp.id, enabled: false }),
        });
        renderPromConfig();
      },
    });
    tplBox.appendChild(el("div", {
      style: "display:flex;align-items:center;gap:10px;padding:10px 0;border-bottom:1px solid rgba(255,255,255,.06)",
    }, [
      el("div", { style: "min-width:140px" }, [
        el("strong", { class: "small", text: tp.name }),
      ]),
      el("span", { class: "muted small", style: "flex:1", text: tp.description }),
      el("span", {
        class: "badge " + (tp.default_severity === "critical" ? "bad" : "dim"),
        text: tp.default_severity,
      }),
      thr,
      on,
      off,
    ]));
  });

  // 已启用规则（折叠里）：中文化常见名
  const zhName = {
    NodeHostDown: "主机离线",
    NodeCpuHigh: "CPU 过高",
    NodeMemoryHigh: "内存过高",
    NodeDiskHigh: "磁盘过高",
    NodeLoadHigh: "负载过高",
    TargetDown: "探测失败",
    PrometheusJobMissing: "采集丢失",
    PrometheusNotConnectedToAlertmanager: "未连 Alertmanager",
    DiskUsageHigh: "磁盘过高",
    MemoryLow: "内存不足",
  };
  let n = 0;
  (r.files || []).forEach((f) => {
    (f.groups || []).forEach((g) => {
      (g.rules || []).forEach((rule) => {
        n++;
        const sev = (rule.labels && rule.labels.severity) || "";
        const label = zhName[rule.alert] || rule.alert || rule.record || "-";
        const line = el("div", {
          style: "display:flex;align-items:center;gap:10px;padding:8px 0",
        }, [
          pcBadge(sev || "on", sev === "critical" ? "bad" : sev === "warning" ? "warn" : "ok"),
          el("strong", { class: "small", text: label }),
          el("span", { class: "muted small", text: rule.alert || "" }),
          el("span", { class: "muted small", style: "margin-left:auto", text: rule.for ? "持续 " + rule.for : "" }),
        ]);
        if (f.managed_by && rule.simple_editable) {
          line.appendChild(el("button", {
            class: "btn ghost small",
            text: "停用",
            onclick: async () => {
              await api("/api/promconfig/rules/update", {
                method: "POST",
                body: JSON.stringify({ file_path: f.path, alert: rule.alert, enabled: false }),
              });
              renderPromConfig();
            },
          }));
        }
        box.appendChild(line);
      });
    });
  });
  const cnt = $("pc-rules-count");
  if (cnt) cnt.textContent = String(n);
}

function pcFillRegisterAddr() {
  const sel = $("pc-ne-asset");
  const inp = $("pc-ne-register");
  if (!sel || !inp) return;
  const a = (state.assets || []).find((x) => x.id === sel.value);
  const host = (a && (a.monitor_host || a.host)) || "";
  // 换主机就覆盖地址，避免沿用上一台的 IP
  const addressHost = host.includes(":") && !host.startsWith("[") ? "[" + host + "]" : host;
  inp.value = host ? addressHost + ":9100" : "";
}

on("pc-ne-asset", "change", pcFillRegisterAddr);

async function renderPcNodeExporter() {
  const box = $("promconfig-ne");
  const sel = $("pc-ne-asset");
  if (!box) return;
  if (sel && state.assets) {
    const host = (state.assets || []).find((asset) => asset.id === monitorState.host) || state.assets[0];
    const changed = sel.value !== (host || {}).id;
    fillSelect("pc-ne-asset", host ? [{ v: host.id, t: host.display_name || host.id }] : []);
    if (changed) pcFillRegisterAddr();
  }
  box.innerHTML = "";
}

on("promconfig-refresh", "click", () => renderPromConfig());
on("promconfig-validate", "click", async () => {
  if (!confirm("执行 promtool 校验并热重载 Prometheus？")) return;
  pcSetStatus("校验中…");
  const r = await api("/api/promconfig/validate", { method: "POST", body: "{}" });
  if (r.ok) {
    pcSetStatus("校验通过并已热重载");
    alert("校验通过，已热重载");
  } else {
    pcSetStatus("校验/重载失败", "error");
    alert("失败: " + (r.error || "") + " " + JSON.stringify(r.detail || r));
  }
  renderPromConfig();
});
on("promconfig-rollback", "click", async () => {
  const path = prompt("要回滚的配置路径（如 prometheus.yml / file_sd/ayana-nodes.json / rules/ayana-node-alerts.yml）");
  if (!path) return;
  const r = await api("/api/promconfig/rollback", {
    method: "POST",
    body: JSON.stringify({ path }),
  });
  if (!r.ok) alert("回滚失败: " + (r.error || r.detail || ""));
  else alert("已回滚 " + path);
  renderPromConfig();
});
on("pc-target-add", "click", async () => {
  const address = ($("pc-target-addr") || {}).value || "";
  const asset = ($("pc-target-asset") || {}).value || "";
  const labels = {};
  if (asset) labels.asset = asset;
  const r = await api("/api/promconfig/targets", {
    method: "POST",
    body: JSON.stringify({ address, labels }),
  });
  if (!r.ok) alert("添加失败: " + (r.error || r.detail || ""));
  const a = $("pc-target-addr");
  if (a) a.value = "";
  renderPromConfig();
});
on("pc-ne-check", "click", async () => {
  const asset = ($("pc-ne-asset") || {}).value;
  const r = await api("/api/promconfig/node-exporter?asset_id=" + encodeURIComponent(asset || ""));
  const box = $("promconfig-ne");
  if (!box || (($("pc-ne-asset") || {}).value || "") !== asset) return;
  if (!r.ok) {
    box.innerHTML = "";
    box.appendChild(el("p", { class: "error", text: String(r.error || "检查失败") }));
    return;
  }
  const s = r.status || {};
  box.innerHTML = "";
  box.appendChild(el("p", {
    class: "small",
    text: `安装=${s.installed ? "是" : "否"} · 运行=${s.active ? "是" : "否"} · 9100监听=${s.port_9100 ? "是" : "否"} · ${s.load_state || ""}`,
  }));
  if (s.error_active || s.error_port) {
    box.appendChild(el("p", { class: "muted small", text: (s.error_active || "") + " " + (s.error_port || "") }));
  }
});
async function pcNodeAction(action) {
  const asset = ($("pc-ne-asset") || {}).value;
  if (action === "stop" && !confirm("停止 " + asset + " 的采集器？")) return;
  const r = await api("/api/promconfig/node-exporter", {
    method: "POST",
    body: JSON.stringify({ asset_id: asset, action, listen_address: "127.0.0.1:9100" }),
  });
  const box = $("promconfig-ne");
  if (!box || (($("pc-ne-asset") || {}).value || "") !== asset) return;
  box.innerHTML = "";
  if (!r.ok) {
    box.appendChild(el("p", { class: "error", text: String((r.error || "") + " " + (r.detail || "")) }));
    return;
  }
  const s = r.status || r;
  box.appendChild(el("p", {
    class: "small",
    text: `${asset}: ${s.active || s.running ? "运行中" : "未运行"}${s.mode ? " · " + s.mode : ""}`,
  }));
}
on("pc-ne-start", "click", () => pcNodeAction("start"));
on("pc-ne-stop", "click", () => pcNodeAction("stop"));
on("pc-ne-register-btn", "click", async () => {
  const asset = ($("pc-ne-asset") || {}).value;
  const address = (($("pc-ne-register") || {}).value || "").trim();
  const box = $("promconfig-ne");
  if (box) box.innerHTML = '<p class="muted small">接入中，可能需要 1-2 分钟…</p>';
  const r = await api("/api/promconfig/node-exporter/adopt", {
    method: "POST",
    body: JSON.stringify({ asset_id: asset, address }),
  });
  if ((($("pc-ne-asset") || {}).value || "") !== asset) return;
  if (!r.ok) {
    if (box) {
      box.innerHTML = "";
      box.appendChild(el("p", { class: "error", text: String((r.error || "") + " " + (r.detail || "")) }));
    }
    return;
  }
  if (box) {
    box.innerHTML = "";
    box.appendChild(el("p", {
      class: "small",
      style: "color:var(--ok)",
      text: "已接入 " + r.asset_id + " → " + r.address,
    }));
    (r.steps || []).forEach((s) => {
      box.appendChild(el("p", {
        class: "muted small",
        text: "· " + s.step + ": " + (s.ok ? "成功" : "失败"),
      }));
    });
  }
  renderMonitor();
});

/* ---- 业务检查 ---- */
function checkHostLabel(assetId) {
  return ((state.assets || []).find((asset) => asset.id === assetId) || {}).display_name || "已登记主机";
}

function checkFieldValueLabel(name, value) {
  const field = ((checkForms.checks || {}).fields || []).find((item) => item.name === name);
  return (field && (field.value_labels || {})[value]) || "未设置";
}

function checkStateLabel(check) {
  if (!check.enabled) return "已停用";
  if (!check.last_at) return "等待首次检查";
  return { ok: "正常", fail: "异常", unknown: "未能确定结果", no_data: "暂无结果" }[check.last_state] || "暂无结果";
}

function checkTypeLabel(check) {
  const params = check.params || {};
  const target = check.kind === "port" ? " · " + params.port : check.kind === "service" ? " · " + params.unit : "";
  return checkFieldValueLabel("kind", check.kind) + target;
}

function checkRecentResult(check) {
  const box = el("div", { class: "small" }, [el("div", {
    text: check.last_at ? fmtTime(check.last_at) : "尚未执行",
  })]);
  if (check.last_detail) box.appendChild(el("details", { class: "assist-debug" }, [
    el("summary", { text: "高级：执行详情" }),
    el("pre", { class: "code-block", text: check.last_detail }),
  ]));
  return box;
}

async function refreshResourceAfterCheck(assetId, showResources = false) {
  if (showResources && state.tab === "monitor") {
    monitorState.host = assetId;
    setMonitorSub("metrics");
    syncChecksAsset();
  }
  if (state.tab === "monitor" && state.monitorSub === "metrics") return renderMonitor();
  return renderChecks();
}

function nativeCheckActions(check) {
  const refresh = () => refreshResourceAfterCheck(check.asset_id);
  const failed = (res) => showModal("操作未完成", [el("p", { text: humanFormError(res, "请检查主机连接和操作权限后重试。") })]);
  return el("div", { class: "monitor-business-actions" }, [
    el("button", {
      type: "button", class: "btn ghost small", text: "立即测",
      onclick: async () => {
        const res = await api("/api/checks/run", { method: "POST", body: JSON.stringify({ id: check.id }) });
        if (!res.ok) return failed(res);
        return refresh();
      },
    }),
    el("button", {
      type: "button", class: "btn ghost small", text: check.enabled ? "停用" : "启用",
      onclick: async () => {
        const res = await api("/api/checks/update", { method: "POST", body: JSON.stringify({ id: check.id, enabled: !check.enabled }) });
        if (!res.ok) return failed(res);
        return refresh();
      },
    }),
    el("button", {
      type: "button", class: "btn ghost small", text: "删除",
      onclick: () => showModal("删除检查", [
        el("p", { text: `确认删除「${check.name}」？此操作会中断该检查的告警。` }),
        el("button", {
          type: "button", class: "btn danger", text: "确认删除",
          onclick: async () => {
            const res = await api("/api/checks/delete", { method: "POST", body: JSON.stringify({ id: check.id }) });
            if (!res.ok) return failed(res);
            $("modal").classList.add("hidden");
            return refresh();
          },
        }),
      ]),
    }),
  ]);
}

// Prometheus 来源的检查是采集结果的投影，没有独立配置记录。删除按钮的作用是
// 移除产生它的采集任务，所以必须拿到 series 的 job 标签才能定位。
function promCheckActions(item) {
  const labels = item.labels || {};
  const job = String(labels.job || "").trim();
  const instance = String(labels.instance || "").trim();
  if (item.required) {
    return el("span", { class: "muted small", text: "规则可在高级入口配置" });
  }
  if (!job) {
    return el("span", { class: "muted small", text: "无法定位来源配置" });
  }
  const failed = (res) => showModal("操作未完成", [
    el("p", { text: humanFormError(res, "未能删除该采集任务，请检查 Prometheus 配置后重试。") }),
  ]);
  return el("button", {
    type: "button", class: "btn ghost small", text: "删除",
    onclick: () => showModal("删除采集任务", [
      el("p", { text: `确认删除采集任务「${job}」？` }),
      el("p", {
        class: "muted small",
        text: `该任务的采集目标${instance ? `（${instance}）` : ""}与相关业务检查会一起消失，Prometheus 配置会按事务校验并重载，失败自动还原。`,
      }),
      el("button", {
        type: "button", class: "btn danger", text: "确认删除",
        onclick: async () => {
          const res = await api("/api/promconfig/jobs/delete", {
            method: "POST", body: JSON.stringify({ job_name: job }),
          });
          if (!res.ok) return failed(res);
          $("modal").classList.add("hidden");
          return refreshResourceAfterCheck(item.asset_id);
        },
      }),
    ]),
  });
}

let checksRenderVersion = 0;
async function renderChecks() {
  const version = ++checksRenderVersion;
  const chosen = (($("chk-asset") || {}).value || "");
  const hasDraft = !!(($("chk-asset") || {}).dataset || {}).formDraft;
  fillSelect("chk-asset", [{ v: "", t: "请选择主机" }, ...(state.assets || []).map((a) => ({ v: a.id, t: a.display_name || a.id }))]);
  if (chosen || hasDraft) setVal("chk-asset", chosen);
  syncChecksAsset();
  const formLoad = ensureCheckForm("checks").then(() => chkKindChanged()).catch(() => {
    checkFormNote("chk-form-msg", ["无法加载检查表单定义，请刷新后重试。"], "error");
  });
  const list = $("chk-list");
  const act = $("chk-activity");
  if (!list) return;
  list.innerHTML = '<p class="muted small">加载中…</p>';
  const focusAsset = (($("chk-asset") || {}).value || monitorState.host || "").trim();
  const q = focusAsset ? `?asset_id=${encodeURIComponent(focusAsset)}` : "";
  const [cRes, aRes] = await Promise.all([
    api("/api/checks" + q).catch(() => ({ ok: false, error: "network" })),
    api("/api/checks/activity").catch(() => ({ ok: false })),
    formLoad,
  ]);
  if (version !== checksRenderVersion) return;
  list.innerHTML = "";
  if (!cRes.ok) {
    const err = cRes.error || "";
    const isDenied = err === "denied" || (cRes.message || "").includes("denied");
    list.appendChild(el("p", {
      class: "error",
      text: isDenied
        ? "当前账号没有查看业务检查的权限，请联系管理员授权。"
        : "加载失败：" + humanFormError(cRes, "暂时无法加载业务检查，请稍后重试。"),
    }));
    return;
  }
  let rows = cRes.checks || [];
  if (focusAsset) rows = rows.filter((c) => c.asset_id === focusAsset);
  list.appendChild(el("p", {
    class: "muted small",
    text: `来源：Ayana 原生检查${focusAsset ? " · 主机 " + checkHostLabel(focusAsset) : " · 全部主机"} · 共 ${rows.length} 项`,
  }));
  if (!rows.length) {
    list.appendChild(el("p", {
      class: "muted small",
      text: focusAsset
        ? "该主机还没有业务检查。可在上方添加端口、服务或只读命令检查。"
        : "还没有检查。选主机和类型，点「添加检查」。",
    }));
  } else {
    const table = el("table", { class: "table" });
    table.appendChild(el("tr", {}, [
      el("th", { text: "名称" }),
      el("th", { text: "类型" }),
      el("th", { text: "来源" }),
      el("th", { text: "状态" }),
      el("th", { text: "间隔 / 失败阈值 / 级别" }),
      el("th", { text: "最近" }),
      el("th", { text: "操作" }),
    ]));
    rows.forEach((c) => {
      const st = c.last_state === "ok" ? "ok" : c.last_state === "fail" ? "bad" : "dim";
      table.appendChild(el("tr", {}, [
        el("td", { class: "small" }, [
          el("div", { text: c.name }),
          el("div", { class: "muted small", text: checkHostLabel(c.asset_id) }),
        ]),
        el("td", {
          class: "small",
          text: checkTypeLabel(c),
        }),
        el("td", {}, [badge("原生", "dim")]),
        el("td", {}, [pcBadge(checkStateLabel(c), st)]),
        el("td", {
          class: "small",
          text: `每 ${c.interval_sec ?? getSchemaDefault("checks", "interval_sec")} 秒 / 失败 ${c.fail_threshold ?? getSchemaDefault("checks", "fail_threshold")} 次 / ${checkFieldValueLabel("severity", c.severity)}`,
        }),
        el("td", {}, [checkRecentResult(c)]),
        el("td", {}, [nativeCheckActions(c)]),
      ]));
    });
    list.appendChild(table);
  }
  if (act) {
    act.innerHTML = "";
    const items = ((aRes && aRes.activity) || []).filter((item) => !focusAsset || item.asset_id === focusAsset);
    if (!items.length) act.appendChild(el("p", { class: "muted small", text: "暂无动态" }));
    items.slice(0, 20).forEach((x) => {
      act.appendChild(el("p", {
        class: "small",
        style: "margin:4px 0",
        text: `${fmtTime(x.at)} · ${checkHostLabel(x.asset_id)} / ${x.name} · ${checkStateLabel({ enabled: true, last_at: x.at, last_state: x.state })}`,
      }));
    });
  }
}

function chkKindChanged() {
  const k = ($("chk-kind") || {}).value;
  const p = $("chk-params-port"), s = $("chk-params-service"), c = $("chk-params-command");
  if (p) p.classList.toggle("hidden", k !== "port");
  if (s) s.classList.toggle("hidden", k !== "service");
  if (c) c.classList.toggle("hidden", k !== "command");
  resetCheckConditionalFields();
}
on("chk-kind", "change", chkKindChanged);
on("chk-expect", "change", () => resetCheckConditionalFields());
on("chk-refresh", "click", () => renderChecks());
on("chk-asset", "change", () => {
  if ($("chk-asset")) $("chk-asset").dataset.formDraft = "1";
  renderChecks();
});

/* ---- 业务检查表单：默认值、字段约束与提交校验 ---- */
const checkFormState = {
  checks: { revision: 0 },
};
const checkForms = {};
const checkFormLoads = {};

async function ensureCheckForm(domain) {
  if (checkForms[domain]) return checkForms[domain];
  if (checkFormLoads[domain]) return checkFormLoads[domain];
  checkFormLoads[domain] = (async () => {
    const res = await api("/api/assist/form?domain=" + encodeURIComponent(domain));
    if (!res.ok || !res.form || !Array.isArray(res.form.fields)) {
      throw new Error("无法读取当前表单定义，请刷新后重试。");
    }
    checkForms[domain] = res.form;
    res.form.fields.forEach((field) => {
      const node = $(field.control || field.control_id);
      if (!node) return;
      if (node.tagName === "SELECT" && Array.isArray(field.values)) {
        const previous = node.value;
        node.innerHTML = "";
        node.appendChild(el("option", { value: "", text: "请选择" + field.label }));
        field.values.forEach((value) => node.appendChild(el("option", {
          value, text: (field.value_labels || {})[value] || value,
        })));
        node.value = previous || (field.default != null ? String(field.default) : "");
        if (!previous && field.default != null) markCheckField(node, "默认值", "");
      }
      if (node.value === "" && field.default != null) {
        node.value = field.default;
        markCheckField(node, "默认值", "");
      }
      if (field.minimum != null) node.min = String(field.minimum);
      if (field.maximum != null) node.max = String(field.maximum);
      if (field.max_length != null) node.maxLength = field.max_length;
      if (field.pattern) node.pattern = field.pattern;
      if (field.help) node.title = field.help;
      node.dataset.formField = field.name;
      if (!node.dataset.formWatched) {
        node.dataset.formWatched = "1";
        ["input", "change"].forEach((event) => node.addEventListener(event, () => {
          const session = checkFormState[domain];
          session.revision += 1;
          markCheckField(node, "已修改", "edited");
        }));
      }
    });
    return res.form;
  })();
  try { return await checkFormLoads[domain]; }
  finally { delete checkFormLoads[domain]; }
}

function markCheckField(node, text, source) {
  const label = node && node.closest("label");
  if (!label) return;
  let badge = label.querySelector(".check-field-source");
  if (!badge) {
    badge = el("span", { class: "check-field-source" });
    label.appendChild(badge);
  }
  badge.textContent = text;
  badge.className = "check-field-source " + (source || "");
}

function collectCheckFields() {
  const form = checkForms.checks;
  if (!form) throw new Error("检查表单定义尚未加载，请稍后重试。");
  const fields = {};
  form.fields.forEach((field) => {
    const node = $(field.control || field.control_id);
    if (!node) return;
    const value = node.value;
    fields[field.name] = field.type === "integer" && value !== "" && Number.isFinite(Number(value))
      ? Number(value) : value;
  });
  return Object.fromEntries(form.fields
    .filter((field) => fieldApplies(field.applicable_if, fields) && Object.prototype.hasOwnProperty.call(fields, field.name))
    .map((field) => [field.name, fields[field.name]]));
}

function fieldApplies(condition, fields) {
  if (!condition) return true;
  if (Array.isArray(condition.all)) return condition.all.every((rule) => fieldApplies(rule, fields));
  if (Array.isArray(condition.any)) return condition.any.some((rule) => fieldApplies(rule, fields));
  if (Object.prototype.hasOwnProperty.call(condition, "equals")) return fields[condition.field] === condition.equals;
  if (Array.isArray(condition.in)) return condition.in.includes(fields[condition.field]);
  return false;
}

function resetCheckConditionalFields() {
  const form = checkForms.checks;
  if (!form) return;
  const values = {};
  form.fields.forEach((field) => { values[field.name] = (($(field.control || field.control_id) || {}).value || ""); });
  form.fields.forEach((field) => {
    const node = $(field.control || field.control_id);
    if (!node) return;
    if (!fieldApplies(field.applicable_if, values)) {
      node.value = "";
      markCheckField(node, "", "");
    } else if (field.applicable_if && node.value === "" && field.default != null) {
      node.value = field.default;
      markCheckField(node, "默认值", "");
    }
  });
  updateCheckSummary();
}

function getSchemaDefault(domain, name) {
  const field = ((checkForms[domain] || {}).fields || []).find((item) => item.name === name);
  return field && field.default != null ? field.default : null;
}

function humanFormError(res, fallback) {
  if (res && typeof res.message === "string" && res.message.trim() && !/^[a-z][a-z_0-9.]+$/i.test(res.message.trim())) return res.message;
  const messages = {
    denied: "当前账号没有此操作的权限，请联系管理员授权。",
    approval_required: "此操作需要管理员批准，请先完成审批。",
    bad_name: "检查名称不符合要求，请使用可读的名称并检查长度。",
    bad_asset: "选择的主机不存在或已停用，请重新选择。",
    asset_not_found: "选择的主机不存在，请重新选择。",
    bad_kind: "请选择系统支持的检查方式。",
    bad_params: "检查目标不完整或格式不正确，请核对标出的字段。",
    bad_expect: "探测结果的判断条件不完整，请核对期望内容。",
    conflict: "此检查已存在，请修改名称或编辑现有检查。",
    llm_unavailable: "语言模型暂时不可用，请稍后重试，或自行填写表单。",
    bad_response: "服务器返回的内容无法读取，请稍后重试。",
  };
  return messages[(res || {}).error] || fallback || "操作未完成，请核对配置后重试。";
}

function checkFormNote(boxId, lines, cls) {
  const box = $(boxId);
  if (!box) return;
  box.innerHTML = "";
  (lines || []).forEach((t) => {
    box.appendChild(el("div", { class: cls || "muted small", text: t, style: "margin:2px 0" }));
  });
}

function setVal(id, v) {
  const n = $(id);
  if (!n || v == null) return;
  n.value = v;
}

/** 实时人话摘要：前端固定模板，禁止 AI 生成 */
function updateCheckSummary() {
  const box = $("chk-summary");
  if (!box) return;
  const read = (id) => (($(id) || {}).value || "").trim();
  const kind = read("chk-kind");
  const assetId = read("chk-asset");
  const asset = ((state.assets || []).find((a) => a.id === assetId) || {}).display_name || assetId || "（未选主机）";
  const name = read("chk-name") || "（自动生成名称）";
  const interval = read("chk-interval") || (getSchemaDefault("checks", "interval_sec") != null ? "默认 " + getSchemaDefault("checks", "interval_sec") : "待设置");
  const fails = read("chk-threshold") || (getSchemaDefault("checks", "fail_threshold") != null ? "默认 " + getSchemaDefault("checks", "fail_threshold") : "待设置");
  const severity = { info: "提示", warning: "警告", critical: "严重" }[read("chk-severity") || getSchemaDefault("checks", "severity")] || "待设置";
  let target = "检查方式尚未确定";
  if (kind === "port") target = `端口 ${read("chk-port") || "待补充"}（${(read("chk-proto") || String(getSchemaDefault("checks", "params.proto") || "待设置")).toUpperCase()}）`;
  if (kind === "service") target = `服务「${read("chk-unit") || "待补充"}」是否运行`;
  if (kind === "command") target = `探测命令「${read("chk-cmd") || "待补充"}」`;
  box.textContent = `准备在「${asset}」添加检查「${name}」：${target}；每 ${interval} 秒检测，连续 ${fails} 次失败触发${severity}告警。核对并确认创建后才会保存。`;
}

["chk-asset", "chk-kind", "chk-name", "chk-port", "chk-proto", "chk-unit", "chk-cmd",
  "chk-expect", "chk-expect-val", "chk-interval", "chk-threshold", "chk-severity"].forEach((id) => {
  on(id, "change", updateCheckSummary);
  on(id, "input", updateCheckSummary);
});

function checkFormFieldLabel(domain, name) {
  const field = ((checkForms[domain] || {}).fields || []).find((f) => f.name === name);
  return field ? field.label : "配置内容";
}

on("monitor-detect", "click", () => {
  const asset = monitorState.host || (($("monitor-host") || {}).value || "") || (($("pc-ne-asset") || {}).value || "");
  if (!asset) {
    const box = $("monitor-install-box");
    if (box) box.innerHTML = '<p class="muted small">先选一台主机</p>';
    return;
  }
  pcRunAdoptFlow(asset);
});

on("overview-goto-monitor", "click", () => {
  setMonitorSub("metrics");
  activateTab("monitor", "");
});
on("overview-goto-incidents", "click", () => activateTab("incidents", ""));
on("overview-goto-notify", "click", () => activateTab("notify", ""));

function checkPayloadSummary(payload) {
  const asset = ((state.assets || []).find((a) => a.id === payload.asset_id) || {}).display_name || payload.asset_id;
  const params = payload.params || {};
  let target = "";
  if (payload.kind === "port") target = "检查端口 " + params.port + " 是否监听（" + String(params.protocol || "").toUpperCase() + "）";
  if (payload.kind === "service") target = "检查服务「" + params.unit + "」是否运行";
  if (payload.kind === "command") {
    target = "运行受限探测命令：" + (params.argv || []).map((arg) => /\s/.test(arg) ? JSON.stringify(arg) : arg).join(" ");
    const expect = payload.expect || {};
    if (expect.output_contains != null) target += "；输出需包含「" + expect.output_contains + "」";
    else if (expect.output_not_contains != null) target += "；输出不能包含「" + expect.output_not_contains + "」";
    else target += "；命令成功结束时视为正常";
  }
  return [
    "将在「" + asset + "」创建检查「" + payload.name + "」。", target + "。",
    "每 " + payload.interval_sec + " 秒检测，连续 " + payload.fail_threshold + " 次失败后触发" + ({ info: "提示", warning: "警告", critical: "严重" }[payload.severity] || "") + "告警。",
  ];
}

async function prepareCheckSubmit() {
  const button = $("chk-add");
  if (button && button.disabled) return;
  if (button) button.disabled = true;
  try {
    await ensureCheckForm("checks");
    const fields = collectCheckFields();
    const session = checkFormState.checks;
    const formRevision = session.revision;
    const snapshot = JSON.stringify(fields);
    const validation = await api("/api/checks/validate", { method: "POST", body: JSON.stringify({ fields }) });
    if (formRevision !== session.revision || snapshot !== JSON.stringify(collectCheckFields())) {
      checkFormNote("chk-form-msg", ["校验期间表单已修改，请重新点击添加以核对最新配置。"], "error");
      return;
    }
    if (!validation.ok || !validation.payload) {
      const issues = (validation.issues || []).map((item) => (item.label || "配置") + "：" + item.message);
      checkFormNote("chk-form-msg", issues.length ? issues : [humanFormError(validation, "检查配置尚不完整，请核对后再提交。")], "error");
      return;
    }
    const payload = validation.payload;
    const summary = checkPayloadSummary(payload);
    const defaulted = (validation.defaulted || []).map((name) => checkFormFieldLabel("checks", name));
    if (defaulted.length) summary.push("未指定的设置采用默认值：" + defaulted.join("、") + "。");
    summary.push("确认后才会保存并启用此检查。取消不会创建。" );
    confirmFormAction("确认创建业务检查", summary, async () => {
      const res = await api("/api/checks", { method: "POST", body: JSON.stringify(payload) });
      if (res.ok) {
        checkFormNote("chk-form-msg", ["检查已创建，已更新这台主机的资源与业务状态。"]);
        await refreshResourceAfterCheck(payload.asset_id, true);
      } else checkFormNote("chk-form-msg", [humanFormError(res, "检查未能创建，请核对后重试。")], "error");
      return res;
    }, () => formRevision === checkFormState.checks.revision && snapshot === JSON.stringify(collectCheckFields()));
  } catch (_) {
    checkFormNote("chk-form-msg", ["未能完成提交前校验，请刷新后重试。检查尚未创建。"], "error");
  } finally {
    if (button) button.disabled = false;
  }
}
on("chk-add", "click", prepareCheckSubmit);

/* ---- 节点守望配对 ---- */
function nwErr(msg, isError = true) {
  const node = $("nw-err");
  if (!node) return;
  node.textContent = msg || "";
  node.classList.toggle("error", !!msg && isError);
  node.classList.toggle("success", !!msg && !isError);
  node.setAttribute("role", msg && isError ? "alert" : "status");
}

function nwShowRole() {
  const role = $("nw-role")?.value || "recv";
  $("nw-recv-box")?.classList.toggle("hidden", role !== "recv");
  $("nw-send-box")?.classList.toggle("hidden", role !== "send");
}

function renderNodeWatchSummary(status) {
  const root = $("nw-status-summary");
  if (!root) return;
  root.innerHTML = "";
  const send = status.send || {}, recv = status.recv || {}, peers = status.peers || [];
  function card(title, label, color, fields) {
    const box = el("div", { class: "nodewatch-status-card" });
    box.appendChild(el("h3", { text: title }));
    box.appendChild(badge(label, color));
    const list = el("dl");
    fields.forEach(([name, value]) => { list.appendChild(el("dt", { text: name })); list.appendChild(el("dd", { text: value })); });
    box.appendChild(list); root.appendChild(box);
  }
  const last = send.last_send || {};
  card("发送心跳", !send.enabled ? "未启用" : last.ok === true ? "发送正常" : last.ok === false ? "发送失败" : "等待发送",
    !send.enabled ? "dim" : last.ok === true ? "ok" : last.ok === false ? "bad" : "warn", [
      ["本机节点", send.node_id || "未配置"], ["目标地址", send.target_url || "未配置"],
      ["心跳间隔", send.interval_sec != null ? `${send.interval_sec} 秒` : "未设置"],
      ["最近发送", last.at ? fmtTime(last.at) : "尚未发送"],
    ]);
  const allowed = recv.allowed_nodes || [];
  card("接收心跳", !recv.enabled ? "未启用" : allowed.length ? "接收已启用" : "等待配对", !recv.enabled ? "dim" : allowed.length ? "ok" : "warn", [
    ["允许的节点", allowed.length ? allowed.join("、") : "尚未配对"],
    ["失联超时", recv.timeout_sec != null ? `${recv.timeout_sec} 秒` : "未设置"],
    ["已观测节点", `${peers.length} 个`],
    ["对外地址", recv.public_base_url || "按当前地址推断"],
  ]);
  if (peers.length) {
    const box = el("div", { class: "nodewatch-status-card nodewatch-peers" });
    box.appendChild(el("h3", { text: "对端状态" }));
    peers.forEach((peer) => {
      const cls = peer.status === "online" ? "ok" : peer.status === "down" || peer.incident_open ? "bad" : "warn";
      const label = peer.status === "online" ? "在线" : peer.status === "down" ? "失联" : peer.status === "suspect" ? "待确认" : "等待心跳";
      box.appendChild(el("div", { class: "nodewatch-peer" }, [
        el("span", { text: peer.node_id || "未命名节点" }), badge(label, cls),
        el("span", { class: "muted small", text: peer.last_seen_at ? "最近心跳 " + fmtTime(peer.last_seen_at) : "尚未收到心跳" }),
      ]));
    }); root.appendChild(box);
  }
}

async function renderNodeWatch(options = {}) {
  if (!options.preserveFeedback) nwErr("");
  const sequence = (renderNodeWatch.sequence || 0) + 1; renderNodeWatch.sequence = sequence;
  nwShowRole();
  try {
    const res = await api("/api/node-watch/status");
    if (sequence !== renderNodeWatch.sequence) return;
    if (!res?.ok) throw new Error(res?.hint || res?.error || "节点状态暂时无法读取，请重试。");
    const st = res.status || {};
    const intervalInput = $("nw-interval");
    if (intervalInput && !intervalInput.dataset.touched && st.send?.interval_sec != null) intervalInput.value = String(st.send.interval_sec);
    const role = $("nw-role");
    if (role && !role.dataset.touched) { role.value = st.send?.enabled && !st.recv?.enabled ? "send" : "recv"; nwShowRole(); }
    renderNodeWatchSummary(st);
    const output = $("nw-status");
    if (output) output.textContent = JSON.stringify({
      send: st.send,
      recv: { enabled: st.recv?.enabled, allowed_nodes: st.recv?.allowed_nodes, timeout_sec: st.recv?.timeout_sec,
        fp: st.recv?.fp, public_base_url: st.recv?.public_base_url, probes_configured: st.recv?.probes_configured },
      peers: (st.peers || []).map((peer) => ({ node_id: peer.node_id, status: peer.status, last_seen_at: peer.last_seen_at, incident_open: peer.incident_open })),
    }, null, 2);
  } catch (error) { if (sequence === renderNodeWatch.sequence) nwErr(error.message || "节点状态暂时无法读取，请重试。"); }
}

on("nw-role", "change", () => { if ($("nw-role")) $("nw-role").dataset.touched = "1"; nwShowRole(); });
on("nw-refresh", "click", renderNodeWatch);
on("nw-interval", "input", () => {
  const input = $("nw-interval");
  if (input) input.dataset.touched = "1";
});
on("nw-save-interval", "click", async () => {
  nwErr("");
  try {
    const raw = ($("nw-interval") && $("nw-interval").value.trim()) || "";
    if (!raw) {
      nwErr("请填写心跳间隔（秒）");
      return;
    }
    const n = Number(raw);
    if (!Number.isInteger(n) || n < 10) {
      nwErr("心跳间隔至少 10 秒");
      return;
    }
    const res = await api("/api/node-watch/settings", {
      method: "POST",
      body: JSON.stringify({ interval_sec: n }),
    });
    if (!res.ok) {
      nwErr(res.error || "save_failed");
      return;
    }
    if ($("nw-interval")?.value.trim() === raw) delete $("nw-interval").dataset.touched;
    nwErr(`已保存：心跳间隔 ${res.interval_sec} 秒`, false);
    await renderNodeWatch({ preserveFeedback: true });
  } catch (e) {
    nwErr(String(e.message || e));
  }
});
async function nwGenerateInvite(rotate) {
  if (nwGenerateInvite.pending) return;
  if (rotate && !confirm("轮换密钥会使使用旧密钥的节点配对失效，需要重新配对。确定轮换并生成新邀请？")) return;
  nwGenerateInvite.pending = true;
  ["nw-gen", "nw-gen-keep"].forEach((id) => { if ($(id)) $(id).disabled = true; });
  nwErr("");
  try {
    const result = await api("/api/node-watch/invite/generate", { method: "POST", body: JSON.stringify({
      node_id: $("nw-node-id")?.value.trim() || "", url: $("nw-url")?.value.trim() || "", rotate,
    }) });
    if (!result.ok) { nwErr(result.hint || result.error || "邀请未生成，请重试。"); return; }
    $("nw-invite-box")?.classList.remove("hidden");
    if ($("nw-invite")) $("nw-invite").value = result.invite || "";
    if ($("nw-fp")) $("nw-fp").textContent = result.fp || "";
    nwErr(rotate ? "新邀请已生成，请使用新指纹重新配对。" : "配对邀请已生成，请在有效期内完成配对。", false);
    await renderNodeWatch({ preserveFeedback: true });
  } catch (_) { nwErr("邀请暂时无法生成，请稍后重试。"); }
  finally { nwGenerateInvite.pending = false; ["nw-gen", "nw-gen-keep"].forEach((id) => { if ($(id)) $(id).disabled = false; }); }
}
on("nw-gen", "click", () => nwGenerateInvite(true));
on("nw-gen-keep", "click", () => nwGenerateInvite(false));

on("nw-copy", "click", () => {
  const t = $("nw-invite");
  if (t) {
    t.select();
    try {
      const copied = document.execCommand("copy");
      nwErr(copied ? "已复制邀请串" : "复制未完成，请选中邀请串手动复制。", !copied);
    } catch (e) {
      nwErr("请手动复制");
    }
  }
});
on("nw-paste", "input", () => { $("nw-parse-box")?.classList.add("hidden"); if ($("nw-p-fp-in")) $("nw-p-fp-in").value = ""; });
on("nw-parse", "click", async () => {
  nwErr("");
  try {
    const invite = ($("nw-paste") && $("nw-paste").value) || "";
    const res = await api("/api/node-watch/invite/parse", {
      method: "POST",
      body: JSON.stringify({ invite }),
    });
    if (($("nw-paste")?.value || "") !== invite) return;
    if (!res.ok) {
      nwErr(res.error || "parse_failed");
      return;
    }
    $("nw-parse-box").classList.remove("hidden");
    $("nw-p-url").textContent = res.url || "";
    $("nw-p-node").textContent = res.node_id || "";
    $("nw-p-fp").textContent = res.fp || "";
    $("nw-p-fp-in").value = "";
  } catch (e) {
    nwErr(String(e.message || e));
  }
});
on("nw-apply", "click", async () => {
  nwErr("");
  try {
    const invite = ($("nw-paste") && $("nw-paste").value) || "";
    const fp = ($("nw-p-fp-in") && $("nw-p-fp-in").value.trim()) || "";
    const intervalRaw = ($("nw-interval") && $("nw-interval").value.trim()) || "";
    if (!invite || $("nw-parse-box")?.classList.contains("hidden")) { nwErr("请先解析配对邀请。"); return; }
    if (!fp || fp !== ($("nw-p-fp")?.textContent || "").trim()) { nwErr("指纹不匹配，请与接收端核对后手动输入。"); return; }
    const body = { invite, fp };
    if (intervalRaw) body.interval_sec = Number(intervalRaw);
    const res = await api("/api/node-watch/invite/apply", {
      method: "POST",
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      nwErr(res.error || "apply_failed");
      return;
    }
    nwErr("已保存并启用发送", false);
    await renderNodeWatch({ preserveFeedback: true });
  } catch (e) {
    nwErr(String(e.message || e));
  }
});

/* ---- 外部事务 ---- */
const extState = { txs: [], editingId: "" };

function extStatusBadge(s) {
  const map = {
    success: "ok", running: "warn", failure: "bad", timeout: "bad", unknown: "muted",
  };
  const labels = {success:"成功", running:"执行中", failure:"失败", timeout:"超时", unknown:"结果未知"};
  return el("span", { class: "badge " + (map[s] || "muted"), text: labels[s] || "暂无执行" });
}

async function renderExtTransactions() {
  const root = $("ext-tx-list");
  const formCard = $("ext-tx-form-card");
  const detailCard = $("ext-tx-detail-card");
  if (!root) return;
  if (formCard) formCard.classList.add("hidden");
  if (detailCard) detailCard.classList.add("hidden");
  root.innerHTML = "";
  const res = await api("/api/ext/transactions");
  if (!res.ok) {
    root.appendChild(el("div", { class: "card muted", text: res.error || "加载失败" }));
    return;
  }
  extState.txs = res.transactions || [];
  if (!extState.txs.length) {
    root.appendChild(el("div", { class: "card muted", text: "尚无外部任务。点击「接入任务」接入备份、证书等外部任务。" }));
    return;
  }
  const table = el("table", { class: "table", style: "width:100%;font-size:13px" });
  table.appendChild(el("thead", {}, [el("tr", {}, [
    el("th", { text: "任务" }), el("th", { text: "上报状态" }),
    el("th", { text: "最近执行" }), el("th", { text: "最后上报" }),
    el("th", { text: "最后成功" }), el("th", { text: "关联事件" }),
    el("th", { text: "操作" }),
  ])]));
  const tb = el("tbody");
  extState.txs.forEach((tx) => {
    const alerts = [];
    if (tx.alert_on_failure) alerts.push("失败");
    if (tx.alert_on_timeout) alerts.push("超时");
    if (tx.alert_on_missing) alerts.push("漏跑");
    if (tx.alert_on_recovery) alerts.push("恢复");
    if (tx.alert_on_collector) alerts.push("采集");
    const tr = el("tr", {}, [
      el("td", { text: tx.name + (tx.enabled ? "" : "（已禁用）") }),
      el("td", {}, [badge((tx.reporting || {}).label || "状态待确认", (tx.reporting || {}).state || "dim")]),
      el("td", {}, [extStatusBadge(tx.last_status)]),
      el("td", { text: tx.last_report_at ? fmtTime(tx.last_report_at) : "—" }),
      el("td", { text: tx.last_success_at ? fmtTime(tx.last_success_at) : "—" }),
      el("td", {}, tx.open_incident_id ? [el("button", {class:"btn small", text:"查看事件", onclick:()=>openIncidentDetail(tx.open_incident_id)})] : [el("span", {text:"无"})]),
      el("td", {}, [el("button", {
        class: "btn small", text: "详情",
        onclick: () => openExtDetail(tx.id),
      })]),
    ]);
    tb.appendChild(tr);
  });
  table.appendChild(tb);
  root.appendChild(table);
}

function extFillForm(tx) {
  const set = (id, v) => { const n = $(id); if (n) n.value = v == null ? "" : String(v); };
  set("ext-f-key", tx.event_key || "");
  set("ext-f-name", tx.name || "");
  set("ext-f-desc", tx.description || "");
  set("ext-f-source", tx.source_label || "");
  set("ext-f-asset", tx.asset_id || "");
  set("ext-f-watch", tx.watch_mode || "off");
  set("ext-f-grace", tx.grace_sec != null ? tx.grace_sec : 300);
  set("ext-f-interval", tx.expect_interval_sec || 0);
  set("ext-f-timeout", tx.timeout_sec || 0);
  set("ext-f-delay", tx.resolve_delay_sec != null ? tx.resolve_delay_sec : 0);
  const sched = tx.schedule || {};
  set("ext-f-cron", sched.kind === "cron" ? sched.expr : (sched.expr || ""));
  set("ext-f-tz", sched.kind === "cron" ? (sched.tz || "UTC") : "UTC");
  const chk = (id, v) => { const n = $(id); if (n) n.checked = !!v; };
  chk("ext-f-alert-fail", tx.alert_on_failure !== false);
  chk("ext-f-alert-rec", tx.alert_on_recovery !== false);
  chk("ext-f-alert-to", tx.alert_on_timeout !== false);
  chk("ext-f-alert-miss", tx.alert_on_missing !== false);
  chk("ext-f-alert-col", tx.alert_on_collector !== false);
}

function extReadForm() {
  const get = (id) => { const n = $(id); return n ? n.value.trim() : ""; };
  const num = (id, d) => { const v = get(id); return v === "" ? d : Number(v); };
  const chk = (id) => { const n = $(id); return n ? !!n.checked : true; };
  const cron = get("ext-f-cron");
  const body = {
    event_key: get("ext-f-key"),
    name: get("ext-f-name"),
    description: get("ext-f-desc"),
    source_label: get("ext-f-source"),
    asset_id: get("ext-f-asset"),
    watch_mode: get("ext-f-watch") || "off",
    grace_sec: num("ext-f-grace", 300),
    expect_interval_sec: num("ext-f-interval", 0),
    timeout_sec: num("ext-f-timeout", 0),
    resolve_delay_sec: num("ext-f-delay", 0),
    alert_on_failure: chk("ext-f-alert-fail"),
    alert_on_recovery: chk("ext-f-alert-rec"),
    alert_on_timeout: chk("ext-f-alert-to"),
    alert_on_missing: chk("ext-f-alert-miss"),
    alert_on_collector: chk("ext-f-alert-col"),
  };
  if (cron) {
    body.schedule = { kind: "cron", expr: cron, tz: get("ext-f-tz") || "UTC" };
  }
  return body;
}

function showExtForm(tx) {
  const card = $("ext-tx-form-card");
  const list = $("ext-tx-list");
  const detail = $("ext-tx-detail-card");
  if (list) list.classList.add("hidden");
  if (detail) detail.classList.add("hidden");
  if (!card) return;
  card.classList.remove("hidden");
  const title = $("ext-tx-form-title");
  if (title) title.textContent = tx && tx.id ? "编辑外部任务" : "接入外部任务";
  extState.editingId = (tx && tx.id) || "";
  extFillForm(tx || {});
  const err = $("ext-tx-form-err");
  if (err) err.textContent = "";
}

async function openExtDetail(tid) {
  const card = $("ext-tx-detail-card");
  const list = $("ext-tx-list");
  const form = $("ext-tx-form-card");
  if (list) list.classList.add("hidden");
  if (form) form.classList.add("hidden");
  if (!card) return;
  card.classList.remove("hidden");
  const box = $("ext-tx-detail");
  if (!box) return;
  box.innerHTML = "";
  const res = await api("/api/ext/transactions");
  const tx = (res.transactions || []).find((x) => x.id === tid);
  if (!tx) {
    box.appendChild(el("div", { class: "muted", text: "未找到事务" }));
    return;
  }
  box.appendChild(el("h2", { text: tx.name, style: "margin:0 0 6px" }));
  box.appendChild(el("p", {
    class: "muted small",
    text: `${tx.event_key} · 来源 ${tx.source_label || "—"} · 模式 ${tx.watch_mode}`
      + (tx.resolve_delay_sec ? ` · 恢复防抖 ${tx.resolve_delay_sec}s` : ""),
  }));
  box.appendChild(el("p", { class: "muted small" }, [
    el("span", { text: "最新状态：" }),
    extStatusBadge(tx.last_status),
    el("span", {
      text: `　最后上报 ${tx.last_report_at ? fmtTime(tx.last_report_at) : "—"}`
        + `　最后成功 ${tx.last_success_at ? fmtTime(tx.last_success_at) : "—"}`
        + `　open_incident ${tx.open_incident_id || "无"}`,
    }),
  ]));

  // Token
  const tokBox = el("div", { class: "card", style: "margin:12px 0;background:var(--bg2,transparent)" });
  tokBox.appendChild(el("h3", { text: "API Token", style: "margin:0 0 8px;font-size:14px" }));
  (tx.tokens || []).forEach((t) => {
    tokBox.appendChild(el("div", {
      class: "muted small",
      text: `…${t.token_hint} · ${t.active ? "有效" : "已吊销"} · 创建 ${fmtTime(t.created_at)}`
        + (t.last_used_at ? ` · 最近使用 ${fmtTime(t.last_used_at)}` : ""),
    }));
  });
  const tokMsg = el("div", { class: "small", style: "margin:8px 0;color:var(--warn,#c90)" });
  tokBox.appendChild(tokMsg);
  tokBox.appendChild(el("div", { class: "row-actions" }, [
    el("button", {
      class: "btn small primary", text: "生成 Token",
      onclick: async () => {
        const r = await api(`/api/ext/transactions/${tid}/tokens`, { method: "POST", body: "{}" });
        if (r.ok && r.token) {
          tokMsg.textContent = "新 Token（只显示一次）：" + r.token;
        } else {
          tokMsg.textContent = r.error || "生成失败";
        }
      },
    }),
    el("button", {
      class: "btn small", text: "编辑",
      onclick: () => showExtForm(tx),
    }),
    el("button", {
      class: "btn small", text: tx.enabled ? "禁用" : "启用",
      onclick: async () => {
        await api(`/api/ext/transactions/${tid}/enabled`, {
          method: "POST", body: JSON.stringify({ enabled: !tx.enabled }),
        });
        openExtDetail(tid);
      },
    }),
    el("button", {
      class: "btn small", text: "返回列表",
      onclick: () => renderExtTransactions(),
    }),
  ]));
  box.appendChild(tokBox);

  // Runs
  const runsRes = await api(`/api/ext/transactions/${tid}/runs?limit=30`);
  const runs = (runsRes && runsRes.runs) || [];
  const runBox = el("div");
  runBox.appendChild(el("h3", { text: "执行历史", style: "margin:12px 0 8px;font-size:14px" }));
  if (!runs.length) {
    runBox.appendChild(el("div", { class: "muted small", text: "暂无执行记录" }));
  } else {
    const t2 = el("table", { class: "table", style: "width:100%;font-size:12px" });
    t2.appendChild(el("thead", {}, [el("tr", {}, [
      el("th", { text: "run_id" }), el("th", { text: "状态" }),
      el("th", { text: "kind" }), el("th", { text: "接收时间" }),
      el("th", { text: "消息" }),
    ])]));
    const tb = el("tbody");
    runs.forEach((r) => {
      tb.appendChild(el("tr", {}, [
        el("td", { text: r.run_id }),
        el("td", {}, [extStatusBadge(r.status)]),
        el("td", { text: r.report_kind || "run" }),
        el("td", { text: fmtTime(r.reported_at) }),
        el("td", { text: ellipsize(r.message || r.detail || "", 80), title: String(r.message || r.detail || "") }),
      ]));
    });
    t2.appendChild(tb);
    runBox.appendChild(t2);
  }
  box.appendChild(runBox);
}

function extFormHtml() {
  return `
    <div id="ext-tx-form-err" class="small" style="color:var(--bad,#c33);margin-bottom:8px"></div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
      <label>event_key <input id="ext-f-key" placeholder="mysqlbk.cloud_backup"></label>
      <label>名称 <input id="ext-f-name" placeholder="云盘备份"></label>
      <label>描述 <input id="ext-f-desc"></label>
      <label>来源标识 <input id="ext-f-source" placeholder="backup-agent"></label>
      <label>资产 ID（可选） <input id="ext-f-asset"></label>
      <label>监测模式
        <select id="ext-f-watch">
          <option value="off">不检查漏跑</option>
          <option value="heartbeat">心跳（周期）</option>
          <option value="schedule">计划任务（cron）</option>
        </select>
      </label>
      <label>宽限秒 <input id="ext-f-grace" type="number" value="300"></label>
      <label>心跳周期秒 <input id="ext-f-interval" type="number" value="0"></label>
      <label>执行超时秒 <input id="ext-f-timeout" type="number" value="0"></label>
      <label>恢复防抖秒 <input id="ext-f-delay" type="number" value="0"></label>
      <label>cron 表达式（五段） <input id="ext-f-cron" placeholder="0 0 * * 1"></label>
      <label>时区 <input id="ext-f-tz" value="UTC"></label>
    </div>
    <div style="margin:12px 0;display:flex;gap:16px;flex-wrap:wrap">
      <label><input type="checkbox" id="ext-f-alert-fail" checked> 失败告警</label>
      <label><input type="checkbox" id="ext-f-alert-rec" checked> 恢复通知</label>
      <label><input type="checkbox" id="ext-f-alert-to" checked> 超时告警</label>
      <label><input type="checkbox" id="ext-f-alert-miss" checked> 漏跑告警</label>
      <label><input type="checkbox" id="ext-f-alert-col" checked> 采集异常告警</label>
    </div>
    <div class="row-actions">
      <button class="btn primary" id="ext-tx-save" type="button">保存</button>
      <button class="btn" id="ext-tx-cancel" type="button">取消</button>
    </div>`;
}

function initExtFormDom() {
  const form = $("ext-tx-form");
  if (!form || form.dataset.initialized) return;
  form.dataset.initialized = "1";
  form.innerHTML = extFormHtml();
  on("ext-tx-create-btn", "click", () => showExtForm(null));
  on("ext-tx-refresh", "click", () => renderExtTransactions());
  on("ext-tx-back", "click", () => renderExtTransactions());
  on("ext-tx-cancel", "click", () => renderExtTransactions());
  on("ext-tx-save", "click", async () => {
    const err = $("ext-tx-form-err");
    const body = extReadForm();
    if (!body.event_key || !body.name) {
      if (err) err.textContent = "event_key 与名称必填";
      return;
    }
    let res;
    if (extState.editingId) {
      res = await api(`/api/ext/transactions/${extState.editingId}/update`, {
        method: "POST", body: JSON.stringify(body),
      });
    } else {
      res = await api("/api/ext/transactions", {
        method: "POST", body: JSON.stringify(body),
      });
    }
    if (!res.ok) {
      if (err) err.textContent = (res.error || "保存失败") + (res.detail ? "：" + res.detail : "");
      return;
    }
    await renderExtTransactions();
    if (res.transaction && res.transaction.id) openExtDetail(res.transaction.id);
  });
  // API 示例
  const sample = $("ext-api-sample");
  if (sample) {
    sample.textContent = [
      "# 在事务详情中生成 Token 后：",
      "curl -X POST http://<ayana-host>:6200/api/ext/report \\",
      "  -H 'Authorization: Bearer ext_<token>' \\",
      "  -H 'Content-Type: application/json' \\",
      "  -d '{",
      "    \"event_key\": \"mysqlbk.cloud_backup\",",
      "    \"status\": \"failure\",",
      "    \"severity\": \"warning\",",
      "    \"message\": \"阿里云盘备份失败\",",
      "    \"detail\": \"RefreshTokenExpired\",",
      "    \"run_id\": \"backup-20261019-0000\",",
      "    \"timestamp\": \"2026-10-19T00:00:00+08:00\"",
      "  }'",
      "",
      "# status: running|success|failure|timeout|unknown",
      "# report_kind: run（默认业务）| collector（采集异常，不记业务失败）",
      "# 计划任务漏跑用 schedule=cron 五段表达式；心跳用 expect_interval_sec",
    ].join("\n");
  }
}

// 表单 DOM 在加载时注入一次
initExtFormDom();

/* ---- init ---- */
boot();
