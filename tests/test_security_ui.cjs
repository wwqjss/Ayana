/* Execute the production UI callbacks with controlled network ordering. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.resolve(__dirname, "../ayana/static/app.js"), "utf8");

class Element {
  constructor(tag) {
    this.tagName = tag.toUpperCase(); this.children = []; this.listeners = {};
    this.className = ""; this.style = {}; this.dataset = {}; this.value = ""; this.checked = false; this._text = "";
    this.classList = {
      add: (...names) => { this.className = [...new Set([...this.className.split(" "), ...names])].join(" "); },
      remove: (...names) => { this.className = this.className.split(" ").filter((name) => !names.includes(name)).join(" "); },
      contains: (name) => this.className.split(" ").includes(name),
    };
  }
  set textContent(text) { this._text = String(text); this.children = []; }
  get textContent() { return this._text + this.children.map((child) => child.textContent).join(""); }
  set innerHTML(_) { this._text = ""; this.children = []; }
  appendChild(child) { child.parent = this; this.children.push(child); return child; }
  insertBefore(child, next) { child.parent = this; const i = this.children.indexOf(next); this.children.splice(i < 0 ? this.children.length : i, 0, child); }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((child) => child !== this); }
  get firstChild() { return this.children[0]; }
  get nextSibling() { return this.parent?.children[this.parent.children.indexOf(this) + 1]; }
  setAttribute(name, value) { if (name === "class") this.className = value; else if (name === "checked") this.checked = true; else this[name] = value; }
  addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener); }
  async dispatch(type) { for (const listener of this.listeners[type] || []) await listener({ target: this, preventDefault() {} }); }
  async click() { if (!this.disabled) await this.dispatch("click"); }
  querySelectorAll(selector) {
    const result = [];
    const matches = (node) => selector.startsWith(".") ? node.classList.contains(selector.slice(1)) : node.tagName.toLowerCase() === selector;
    for (const child of this.children) { if (matches(child)) result.push(child); result.push(...child.querySelectorAll(selector)); }
    return result;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}
const deferred = () => { let resolve, reject; const promise = new Promise((done, fail) => { resolve = done; reject = fail; }); return { promise, resolve, reject }; };
const flush = async () => { for (let i = 0; i < 12; i++) await Promise.resolve(); };

function environment(reply = () => ({ ok: true })) {
  const nodes = new Map(), calls = [], sockets = [], terminals = [], dialogs = [], promptReplies = [];
  for (const id of ["term-status", "term-title", "term-host-label", "term-modal", "term-container", "term-close", "term-disconnect", "term-reconnect", "modal", "modal-title", "modal-body", "host-list", "ssh-creds", "drawer", "drawer-title", "drawer-body", "conn-form-stash"]) {
    const node = new Element("div"); nodes.set(id, node);
  }
  const actions = new Element("div"); actions.className = "modal-actions";
  class Terminal {
    constructor() { this.cols = 80; this.rows = 24; this.output = []; terminals.push(this); }
    open() {}
    dispose() { this.disposed = true; }
    onData(callback) { this.data = callback; }
    onResize(callback) { this.resize = callback; }
    write(data) { this.output.push(data); }
  }
  class WebSocket {
    constructor(url) { this.url = url; this.readyState = 0; this.sent = []; sockets.push(this); }
    close() { this.readyState = 3; if (this.onclose) this.onclose(); }
    send(data) { this.sent.push(data); }
  }
  const context = vm.createContext({
    console, Promise, URL, TextEncoder, Uint8Array, location: { protocol: "https:", host: "ayana.test" },
    window: { Terminal, matchMedia: () => ({ matches: false, addEventListener() {}, addListener() {} }) }, WebSocket,
    document: {
      createElement: (tag) => new Element(tag),
      createTextNode: (text) => { const n = new Element("text"); n.textContent = text; return n; },
      querySelector: (selector) => { assert.equal(selector, "#modal .modal-actions"); return actions; },
      querySelectorAll: () => [],
      addEventListener: () => {},
    },
    $: (id) => nodes.get(id), on: (id, type, listener) => nodes.get(id)?.addEventListener(type, listener),
    zh: (s) => s,
    api: async (url, options = {}) => { const call = { url, body: options.body ? JSON.parse(options.body) : null }; calls.push(call); return await reply(call); },
    prompt: () => promptReplies.shift(), confirm: () => true,
    showModal: (title, children) => { dialogs.push(title); nodes.get("modal-title").textContent = title; nodes.get("modal-body").innerHTML = ""; children.forEach((child) => nodes.get("modal-body").appendChild(child)); nodes.get("modal").classList.remove("hidden"); },
    humanFormError: (res, fallback) => res.hint || fallback,
    checkHostLabel: (asset) => asset === "control" ? "Control" : "Sora",
    badge: (text) => { const node = new Element("span"); node.textContent = text; return node; },
    setTabHash: () => {}, fmtTime: () => "",
    fillSelect: () => {}, credLabel: (credential) => credential.name,
  });
  const cut = (start, end) => {
    const a = source.indexOf(start), b = source.indexOf(end, a);
    assert.ok(a >= 0 && b > a, start + " → " + end); return source.slice(a, b);
  };
  for (const [start, end] of [
    ["function emptyState(", "async function api("],
    ["function loopOutcome(", "function confirmFormAction("],
    ["function openDrawer(", "async function renderConnections("],
  ]) vm.runInContext(cut(start, end), context);
  return { nodes, calls, sockets, terminals, dialogs, actions, promptReplies, run: (code) => vm.runInContext(code, context) };
}
const tests = [];
const test = (name, run) => tests.push({ name, run });

const incidentReply = {
  ok: true,
  incident: { id: "inc1", status: "open", generation: 2, created_at: 1, updated_at: 2 },
  summary: {
    title: "TargetDown",
    status_zh: "处理中",
    stage_zh: "观察中",
    why_human: "",
    suggestion: "持续观察中，稍候刷新",
    timeline: [{ time: 1, label: "发现异常", type: "incident_opened" }],
  },
};

test("incident detail shows timeline and raw data without retired proposal controls", async () => {
  const env = environment(() => incidentReply); await env.run('openIncidentDetail("inc1")');
  assert.ok(env.nodes.get("modal-body").textContent.includes("发现异常"));
  assert.deepEqual(env.nodes.get("modal-body").querySelectorAll("button").map((button) => button.textContent),
    ["手动关闭", "原始数据"]);
  assert.equal(env.calls.length, 1); assert.equal(env.calls[0].body, null);
});

(async () => {
  let failures = 0;
  for (const { name, run } of tests) {
    try { await run(); console.log("PASS " + name); }
    catch (error) { failures++; console.error("FAIL " + name); console.error(error); }
  }
  console.log(`${tests.length - failures}/${tests.length} security UI checks passed`);
  process.exitCode = failures ? 1 : 0;
})();
