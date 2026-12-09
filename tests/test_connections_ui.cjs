/* Exercise real host-registration and NodeWatch callbacks against controlled DOM and API ordering. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../ayana/static/app.js"), "utf8");
const deferred = () => { let resolve; const promise = new Promise((done) => { resolve = done; }); return { promise, resolve }; };
const flush = async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); };

class Element {
  constructor(tag, registry) {
    this.tagName = tag.toUpperCase(); this.registry = registry; this.children = []; this.listeners = {};
    this.dataset = {}; this.className = ""; this.value = ""; this.disabled = false; this.open = false; this.attributes = {}; this._text = "";
    this.classList = {
      contains: (name) => this.className.split(/\s+/).includes(name),
      add: (...names) => { this.className = [...new Set([...this.className.split(/\s+/).filter(Boolean), ...names])].join(" "); },
      remove: (...names) => { this.className = this.className.split(/\s+/).filter((name) => !names.includes(name)).join(" "); },
      toggle: (name, force) => { if (force === undefined) force = !this.classList.contains(name); if (force) this.classList.add(name); else this.classList.remove(name); },
    };
  }
  set textContent(value) { this._text = String(value); this.children.forEach((child) => { child.parentElement = null; }); this.children = []; }
  get textContent() { return this._text + this.children.map((child) => child.textContent).join(""); }
  set innerHTML(_) { this.textContent = ""; }
  get innerHTML() { return this.textContent; }
  get isConnected() { return this.tagName === "BODY" || !!this.parentElement?.isConnected; }
  appendChild(child) { child.remove(); child.parentElement = this; this.children.push(child); if (this.tagName === "SELECT" && this.children.length === 1) this.value = child.value; return child; }
  remove() { if (this.parentElement) this.parentElement.children = this.parentElement.children.filter((child) => child !== this); this.parentElement = null; }
  replaceWith(replacement) { const parent = this.parentElement; if (!parent) return; const i = parent.children.indexOf(this); parent.children[i] = replacement; replacement.parentElement = parent; this.parentElement = null; }
  setAttribute(name, value) { this.attributes[name] = String(value); if (name === "class") this.className = String(value); else this[name] = value; if (name === "id") this.registry.set(value, this); }
  getAttribute(name) { return this.attributes[name] ?? this[name] ?? null; }
  addEventListener(type, callback) { (this.listeners[type] ||= []).push(callback); }
  async dispatch(type) { for (const callback of this.listeners[type] || []) await callback({ target: this, preventDefault() {}, stopPropagation() {} }); }
  async click() { if (!this.disabled) await this.dispatch("click"); }
  querySelectorAll(selector) { return this.children.flatMap((child) => [ ...(selector.startsWith(".") ? child.classList.contains(selector.slice(1)) : child.tagName.toLowerCase() === selector) ? [child] : [], ...child.querySelectorAll(selector) ]); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  focus() { this.focused = true; }
  select() { this.selected = true; }
  scrollIntoView() { this.scrolled = true; }
}

const hosts = [{ id: "romi", display_name: "ROMI", enabled: true, host: "10.0.0.14" }];
const nodeStatus = { send: { enabled: true, node_id: "romi", target_url: "https://control.test/heartbeat", interval_sec: 15, last_send: { ok: true, at: 100 } }, recv: { enabled: false, allowed_nodes: [], timeout_sec: 180 }, peers: [{ node_id: "control", status: "online", last_seen_at: 101 }] };

function environment(reply, options = {}) {
  const nodes = new Map(), calls = [], opened = [], confirmations = [], events = {};
  const body = new Element("body", nodes);
  const create = (id, tag = "div") => { const node = new Element(tag, nodes); node.id = id; nodes.set(id, node); body.appendChild(node); return node; };
  ["host-list", "host-list-count", "connections-load-error", "monitor-sub-hosts", "monitor-sub-metrics", "monitor-sub-prom", "tab-monitor", "notify-sub-channels", "notify-sub-messages", "notify-sub-outbox", "notify-sub-nodewatch", "tab-connections", "tab-notify", "modal", "modal-body", "notify-list", "notify-editor-panel", "notify-channel-count", "nw-status-summary", "nw-status", "nw-err", "nw-recv-box", "nw-send-box", "nw-invite-box", "nw-fp", "nw-parse-box", "nw-p-url", "nw-p-node", "nw-p-fp"].forEach((id) => create(id));
  ["drawer", "drawer-title", "drawer-body", "conn-form-stash"].forEach((id) => create(id));
  nodes.get("drawer").classList.add("hidden");
  create("nw-role", "select");
  ["nw-interval", "nw-node-id", "nw-url", "nw-invite", "nw-paste", "nw-p-fp-in"].forEach((id) => create(id, "input"));
  ["nw-refresh", "nw-gen", "nw-gen-keep", "nw-copy", "nw-parse", "nw-apply", "nw-save-interval"].forEach((id) => create(id, "button"));
  const connectionTabs = ["hosts"].map((sub) => { const node = create("connection-" + sub, "button"); node.dataset.sub = sub; return node; });
  const notifyTabs = ["messages", "outbox", "nodewatch"].map((sub) => { const node = create("notify-" + sub, "button"); node.dataset.sub = sub; return node; });
  const state = { tab: "connections", focus: "", connectionsSub: "hosts", notifySub: "messages", aibotStatus: {} };
  const location = { hash: "#connections" };
  const defaults = (url) => {
    if (url === "/api/assets") return { ok: true, assets: hosts };
    if (url === "/api/node-watch/status") return { ok: true, status: nodeStatus };
    if (url === "/api/node-watch/invite/generate") return { ok: true, invite: "INVITE", fp: "fp" };
    if (url === "/api/node-watch/invite/parse") return { ok: true, url: "https://control.test", node_id: "romi", fp: "verified-separately" };
    if (url === "/api/notify/channels") return { ok: true, channels: [] };
    return { ok: true, interval_sec: 30 };
  };
  const context = vm.createContext({
    console, Promise, Date, Map, Set, Number, String, Array, state, location,
    history: { replaceState: (_, __, hash) => { location.hash = hash; } },
    queueMicrotask: (callback) => Promise.resolve().then(callback),
    window: { addEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {}, addListener() {} }) },
    document: { createElement: (tag) => new Element(tag, nodes), createTextNode: (text) => { const node = new Element("text", nodes); node.textContent = text; return node; }, getElementById: (id) => nodes.get(id),
      querySelectorAll: (selector) => selector === "#connections-subnav .subtab" ? connectionTabs : selector === "#notify-subnav .subtab" ? notifyTabs : selector === ".tab-panel" ? [nodes.get("tab-connections"), nodes.get("tab-notify")] : [], addEventListener: (type, callback) => { events[type] = callback; }, execCommand: () => options.copyResult === true },
    $: (id) => nodes.get(id), on: (id, type, callback) => nodes.get(id)?.addEventListener(type, callback),
    api: async (url, settings = {}) => { const request = { url, method: settings.method || "GET", body: settings.body ? JSON.parse(settings.body) : null }; calls.push(request); const result = reply?.(request, defaults); return result === undefined ? defaults(url) : await result; },
    refreshTab() {}, renderPromConfig() {}, renderMonitor() {}, renderMessages() {}, initExtFormDom() {}, renderExtTransactions() {},
    openSettings: (section) => opened.push(section),
    confirm: (text) => { confirmations.push(text); return options.confirmResult !== false; },
    prompt: () => { throw new Error("Secrets must not use browser prompts"); },
    showModal: (title, children) => { const modal = nodes.get("modal-body"); modal.innerHTML = ""; children.forEach((child) => modal.appendChild(child)); nodes.get("modal").classList.remove("hidden"); },
    badge: (text, cls) => { const node = new Element("span", nodes); node.className = "badge " + cls; node.textContent = text; return node; },
    fmtTime: (time) => "时间 " + time,
  });
  const cut = (start, end) => { const a = source.indexOf(start), b = source.indexOf(end, a); assert.ok(a >= 0 && b > a, start); return source.slice(a, b); };
  for (const [start, end] of [["function emptyState(", "async function api("], ["function currentTabFromHash(", "async function boot("], ["function fillSelect(", "async function refreshTab("], ["function openDrawer(", "/* ---- modal ---- */"], ["/* ---- 节点守望配对 ---- */", "/* ---- init ---- */"], ["async function loadNotifyChannels(", "async function loadNotifyOutbox("]]) vm.runInContext(cut(start, end), context);
  return { nodes, calls, opened, confirmations, state, location, events, run: (code) => vm.runInContext(code, context) };
}

const tests = []; const test = (name, run) => tests.push({ name, run });
test("NodeWatch and channel bookmarks land on their notify subviews", async () => {
  const env = environment(); env.location.hash = "#notify/nodewatch";
  assert.equal(env.run("currentTabFromHash().tab"), "notify");
  assert.equal(env.run("currentTabFromHash().focus"), "nodewatch");
  env.run('activateTab("notify", "nodewatch")'); await flush();
  assert.equal(env.location.hash, "#notify/nodewatch");
  assert.equal(env.state.notifySub, "nodewatch");
  assert.equal(env.nodes.get("notify-sub-nodewatch").classList.contains("hidden"), false);
  assert.equal(env.nodes.get("notify-sub-messages").classList.contains("hidden"), true);
  env.run('activateTab("notify", "channels")'); await flush();
  assert.equal(env.state.notifySub, "messages"); assert.deepEqual(env.opened, ["notifications"]);
  assert.equal(env.location.hash, "#notify/messages");
});
test("legacy permission bookmarks fall back to the overview tab", async () => {
  const env = environment(); env.location.hash = "#permissions/effective";
  assert.equal(env.run("currentTabFromHash().tab"), "overview");
  env.run('activateTab("permissions", "effective")');
  assert.equal(env.state.tab, "overview");
});
test("retired permission UI has no navigation, rule editor, API calls, or permanent grants", () => {
  const html = fs.readFileSync(path.join(__dirname, "../ayana/static/index.html"), "utf8");
  assert.ok(!html.includes('data-tab="permissions"')); assert.ok(!html.includes('id="tab-permissions"'));
  for (const retired of ["/api/permissions", "/api/agent-ceiling", "allow_always", "永久允许执行", "matched_rule"]) assert.ok(!source.includes(retired), retired);
});
test("notify subviews switch panels and bookmark without posting", () => {
  const env = environment(); env.state.tab = "notify";
  env.run('setNotifySub("nodewatch")');
  assert.equal(env.nodes.get("notify-sub-nodewatch").classList.contains("hidden"), false);
  assert.equal(env.nodes.get("notify-sub-messages").classList.contains("hidden"), true);
  assert.equal(env.location.hash, "#notify/nodewatch"); assert.equal(env.calls.length, 0);
});
test("connections bookmarks land on the monitor host subpage", async () => {
  const env = environment(); env.location.hash = "#connections";
  assert.equal(env.run("currentTabFromHash().tab"), "connections");
  env.run('activateTab("connections", "")'); await flush();
  assert.equal(env.state.tab, "monitor");
  assert.equal(env.state.monitorSub, "hosts");
  assert.equal(env.nodes.get("monitor-sub-hosts").classList.contains("hidden"), false);
  assert.equal(env.nodes.get("monitor-sub-metrics").classList.contains("hidden"), true);
  assert.equal(env.calls.length, 0);
});
test("host rows start closed and carry no action buttons", async () => {
  const env = environment(); await env.run("renderConnections()");
  const host = env.nodes.get("host-list").children[0];
  assert.equal(host.tagName, "BUTTON");
  assert.equal(env.nodes.get("drawer").classList.contains("hidden"), true);
  assert.equal(host.querySelectorAll("button").length, 0);
  assert.ok(!env.calls.some((call) => call.method !== "GET"));
  assert.deepEqual(env.calls.map((call) => call.url), ["/api/assets"]);
});
test("refresh retains the open detail drawer with the registered monitor address", async () => {
  const env = environment(); await env.run("renderConnections()");
  await env.nodes.get("host-list").children[0].click();
  assert.equal(env.nodes.get("drawer").classList.contains("hidden"), false);
  assert.ok(env.nodes.get("drawer-body").textContent.includes("10.0.0.14"));
  await env.run("renderConnections()");
  assert.equal(env.nodes.get("drawer").classList.contains("hidden"), false);
  assert.ok(env.nodes.get("drawer-body").textContent.includes("10.0.0.14"));
});
test("failed loads retain the previous host list with an explicit error", async () => {
  let fail = false; const env = environment(() => fail ? { ok: false } : undefined);
  await env.run("renderConnections()"); const previous = env.nodes.get("host-list").textContent;
  fail = true; await env.run("renderConnections()");
  assert.equal(env.nodes.get("host-list").textContent, previous);
  assert.ok(env.nodes.get("connections-load-error").textContent.includes("暂时无法加载"));
});
test("a late connections request cannot replace a newer result", async () => {
  const first = deferred(), second = deferred(); let requests = 0;
  const env = environment(({ url }) => url === "/api/assets" ? (++requests === 1 ? first.promise : second.promise) : undefined);
  const old = env.run("renderConnections()"); const next = env.run("renderConnections()");
  second.resolve({ ok: true, assets: [{ ...hosts[0], id: "new", display_name: "New" }] }); await next;
  first.resolve({ ok: true, assets: hosts }); await old;
  assert.ok(env.nodes.get("host-list").textContent.includes("New")); assert.ok(!env.nodes.get("host-list").textContent.includes("ROMI"));
});
test("NodeWatch presents human statuses, preserves interval drafts and selects the configured direction", async () => {
  const env = environment(); await env.run("renderNodeWatch()");
  const summary = env.nodes.get("nw-status-summary").textContent;
  assert.ok(summary.includes("发送正常")); assert.ok(summary.includes("最近发送")); assert.ok(summary.includes("在线"));
  assert.equal(env.nodes.get("nw-role").value, "send"); assert.equal(env.nodes.get("nw-interval").value, "15");
  env.nodes.get("nw-interval").value = "45"; await env.nodes.get("nw-interval").dispatch("input");
  await env.run("renderNodeWatch()"); assert.equal(env.nodes.get("nw-interval").value, "45");
  assert.ok(!summary.includes('"send"')); assert.ok(env.nodes.get("nw-status").textContent.includes('"send"'));
});
test("normal invitation generation reuses the key and canceled rotation sends nothing", async () => {
  const env = environment(); await env.nodes.get("nw-gen-keep").click();
  assert.equal(env.calls.find((call) => call.url.endsWith("/generate")).body.rotate, false); assert.equal(env.confirmations.length, 0);
  const cancel = environment(undefined, { confirmResult: false }); await cancel.nodes.get("nw-gen").click(); assert.equal(cancel.calls.length, 0);
  assert.ok(cancel.confirmations[0].includes("配对失效"));
});
test("fingerprint confirmation is entered manually and stale parsed invitations cannot be displayed", async () => {
  const env = environment(); env.nodes.get("nw-paste").value = "INVITE"; env.nodes.get("nw-p-fp-in").value = "old";
  await env.nodes.get("nw-parse").click(); assert.equal(env.nodes.get("nw-p-fp-in").value, "");
  env.nodes.get("nw-paste").value = "DIFFERENT"; await env.nodes.get("nw-paste").dispatch("input"); assert.equal(env.nodes.get("nw-parse-box").classList.contains("hidden"), true);
  const pending = deferred(); const stale = environment(({ url }) => url.endsWith("/parse") ? pending.promise : undefined);
  stale.nodes.get("nw-parse-box").classList.add("hidden"); stale.nodes.get("nw-paste").value = "FIRST";
  const parsing = stale.nodes.get("nw-parse").click(); stale.nodes.get("nw-paste").value = "SECOND";
  pending.resolve({ ok: true, url: "wrong target", fp: "old" }); await parsing;
  assert.equal(stale.nodes.get("nw-parse-box").classList.contains("hidden"), true);
});
test("pairing requires the manually entered matching fingerprint before posting", async () => {
  const env = environment(); env.nodes.get("nw-paste").value = "INVITE"; await env.nodes.get("nw-parse").click();
  await env.nodes.get("nw-apply").click(); assert.ok(!env.calls.some((call) => call.url.endsWith("/apply")));
  env.nodes.get("nw-p-fp-in").value = "wrong"; await env.nodes.get("nw-apply").click(); assert.ok(!env.calls.some((call) => call.url.endsWith("/apply")));
  env.nodes.get("nw-p-fp-in").value = "verified-separately"; await env.nodes.get("nw-apply").click();
  assert.equal(env.calls.filter((call) => call.url.endsWith("/apply")).length, 1);
  assert.equal(env.calls.find((call) => call.url.endsWith("/apply")).body.fp, "verified-separately");
});
test("failed clipboard writes never report copied and successful status is not styled as an error", async () => {
  const env = environment(); await env.nodes.get("nw-copy").click(); assert.ok(env.nodes.get("nw-err").textContent.includes("手动复制"));
  const success = environment(undefined, { copyResult: true }); await success.nodes.get("nw-copy").click();
  assert.ok(success.nodes.get("nw-err").textContent.includes("已复制")); assert.equal(success.nodes.get("nw-err").classList.contains("error"), false);
});
test("channel loads honor section liveness and newest request on the same moved DOM node", async () => {
  const old = deferred(), next = deferred(); let sequence = 0;
  const env = environment(({ url }) => url === "/api/notify/channels" ? (++sequence === 1 ? old.promise : next.promise) : undefined);
  const first = env.run("loadNotifyChannels({active:()=>true})"), second = env.run("loadNotifyChannels({active:()=>true})");
  next.resolve({ ok: true, channels: [] }); await second;
  old.resolve({ ok: false, error: "stale error" }); await first;
  assert.ok(!env.nodes.get("notify-list").textContent.includes("stale error")); assert.equal(env.nodes.get("notify-editor-panel").open, true);
  const late = deferred(); const inactive = environment(({ url }) => url === "/api/notify/channels" ? late.promise : undefined);
  inactive.run("var stillActive=true"); const loading = inactive.run("loadNotifyChannels({active:()=>stillActive})"); inactive.run("stillActive=false");
  inactive.nodes.get("notify-list").textContent = "New generation"; late.resolve({ ok: false, error: "old failure" }); await loading;
  assert.equal(inactive.nodes.get("notify-list").textContent, "New generation");
});

(async () => {
  let failures = 0;
  for (const { name, run } of tests) { try { await run(); console.log("PASS " + name); } catch (error) { failures++; console.error("FAIL " + name); console.error(error && error.stack ? error.stack : error); } }
  console.log(`${tests.length - failures}/${tests.length} connection UI checks passed`); process.exitCode = failures ? 1 : 0;
})();
