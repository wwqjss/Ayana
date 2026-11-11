// 云管资产下拉：选项必须真正挂进面板（防回归：游离节点渲染）。
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

class El {
  constructor(tag) {
    this.tagName = (tag || "div").toUpperCase();
    this.children = [];
    this.parentElement = null;
    this.attributes = {};
    this.dataset = {};
    this.style = {};
    this.listeners = {};
    this.value = "";
    this.checked = false;
    this.disabled = false;
    this._text = "";
    this.className = "";
    this.id = "";
  }
  get classList() {
    const self = this;
    return {
      contains: (n) => self.className.split(/\s+/).includes(n),
      add: (n) => { if (!self.classList.contains(n)) self.className = (self.className + " " + n).trim(); },
      remove: (n) => { self.className = self.className.split(/\s+/).filter((c) => c !== n).join(" "); },
      toggle(n, force) { const on = force === undefined ? !this.contains(n) : force; if (on) this.add(n); else this.remove(n); return on; },
    };
  }
  set textContent(v) { this._text = String(v); this.children = []; }
  get textContent() { return this._text + this.children.map((c) => c.textContent || "").join(""); }
  set innerHTML(v) { assert.equal(v, "", "动态内容请用 DOM 节点"); this._text = ""; this.children = []; }
  get innerHTML() { return this.textContent; }
  setAttribute(k, v) { v = String(v); this.attributes[k] = v; if (k === "class") this.className = v; else if (k === "id") this.id = v; else this[k] = v; }
  getAttribute(k) { return this.attributes[k] ?? this[k] ?? null; }
  appendChild(c) { if (c.parentElement) c.remove(); c.parentElement = this; this.children.push(c); return c; }
  insertBefore(c, next) { if (c.parentElement) c.remove(); c.parentElement = this; const i = this.children.indexOf(next); this.children.splice(i < 0 ? this.children.length : i, 0, c); return c; }
  remove() { if (this.parentElement) this.parentElement.children = this.parentElement.children.filter((c) => c !== this); this.parentElement = null; }
  addEventListener(t, cb) { (this.listeners[t] ||= []).push(cb); }
  async dispatch(type, fields = {}) {
    const ev = { type, target: this, preventDefault() {}, stopPropagation() {}, ...fields };
    for (const cb of [...(this.listeners[type] || [])]) await cb(ev);
    return ev;
  }
  async click() { if (!this.disabled) return this.dispatch("click"); }
  focus() {}
  matches(sel) {
    sel = sel.trim();
    if (sel.startsWith(".")) return this.classList.contains(sel.slice(1));
    if (sel.startsWith("#")) return this.id === sel.slice(1);
    const m = sel.match(/^([a-z0-9]*)\.([\w-]+)$/i);
    if (m) return (!m[1] || this.tagName === m[1].toUpperCase()) && this.classList.contains(m[2]);
    return this.tagName === sel.toUpperCase();
  }
  querySelectorAll(sel) {
    const out = [];
    const walk = (n) => { for (const c of n.children) { if (c.matches(sel)) out.push(c); walk(c); } };
    walk(this);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  contains(n) { return this === n || this.children.some((c) => c.contains(n)); }
}

function buildContext() {
  const document = {
    body: new El("body"),
    createElement: (t) => new El(t),
    createTextNode: (t) => { const n = new El("text"); n.textContent = t; return n; },
    getElementById: (id) => document.body.querySelector("#" + id),
    querySelector: (s) => document.body.querySelector(s),
    querySelectorAll: (s) => document.body.querySelectorAll(s),
    addEventListener() {},
  };
  const ctx = {
    console, Promise, document,
    state: { user: { is_admin: true, username: "admin" }, csrf: "x", tab: "settings" },
    $: (id) => document.getElementById(id),
    on: () => {},
    api: async (url) => {
      if (url === "/api/settings/global") return { ok: true, ram_connections: [] };
      if (url === "/api/assets") return { ok: true, assets: [
        { id: "kanata", display_name: "KANATA" },
        { id: "sora", display_name: "sora" },
      ] };
      return { ok: true };
    },
    showModal: (title, children) => {
      const body = document.getElementById("modal-body");
      body.innerHTML = "";
      children.forEach((c) => body.appendChild(c));
    },
    closeModal: () => {},
    fmtTime: () => "",
  };
  const context = vm.createContext(ctx);
  const root = path.resolve(__dirname, "..");
  const app = fs.readFileSync(path.join(root, "ayana/static/app.js"), "utf8");
  vm.runInContext(app.slice(app.indexOf("function el("), app.indexOf("async function api(", app.indexOf("function el("))), context);
  const src = fs.readFileSync(path.join(root, "ayana/static/settings.js"), "utf8");
  const helpersStart = src.indexOf("function settingsDescription(");
  vm.runInContext(src.slice(helpersStart, src.indexOf("function settingsFeedback(", helpersStart)), context);
  vm.runInContext(src.slice(src.indexOf("async function settingsCloud("), src.indexOf("async function settingsAbout(", src.indexOf("async function settingsCloud("))), context);
  const modal = new El("div"); modal.setAttribute("id", "modal");
  const modalBody = new El("div"); modalBody.setAttribute("id", "modal-body");
  modal.appendChild(modalBody);
  document.body.appendChild(modal);
  return context;
}

test("asset picker options are mounted inside the dropdown panel", async () => {
  const context = buildContext();
  const root = new El("div");
  context.document.body.appendChild(root);
  const page = {
    root,
    active: () => true,
    setDirty() {}, setBusy() {}, feedback() {},
    button(text, cb) { const b = new El("button"); b.textContent = text; b.addEventListener("click", cb); return b; },
    actions: new El("div"),
  };
  await context.settingsCloud(page);
  const addBtn = root.querySelectorAll("button").find((b) => b.textContent === "添加账户");
  assert.ok(addBtn, "添加账户按钮");
  await addBtn.click();
  const control = root.querySelectorAll("div").find((d) => d.classList.contains("ram-picker-control"));
  assert.ok(control, "资产选择控件");
  await control.click();
  const panel = root.querySelectorAll("div").find((d) => d.classList.contains("ram-picker-panel"));
  assert.ok(panel, "下拉面板存在");
  assert.ok(panel.children.some((c) => c.tagName === "INPUT"), "面板内含搜索框");
  const options = panel.querySelectorAll("div").find((d) => d.classList.contains("ram-picker-options"));
  assert.ok(options, "选项容器在面板内");
  assert.equal(options.children.length, 2);
  assert.equal(options.children[0].textContent, "kanata · KANATA");
  assert.equal(options.children[1].textContent, "sora");
  assert.ok(options.children.every((row) => row.children.some((c) => c.tagName === "INPUT")), "每行含勾选框");
});

test("asset picker filters options by search text", async () => {
  const context = buildContext();
  const root = new El("div");
  context.document.body.appendChild(root);
  const page = {
    root, active: () => true, setDirty() {}, setBusy() {}, feedback() {},
    button(text, cb) { const b = new El("button"); b.textContent = text; b.addEventListener("click", cb); return b; },
    actions: new El("div"),
  };
  await context.settingsCloud(page);
  await root.querySelectorAll("button").find((b) => b.textContent === "添加账户").click();
  const panel = root.querySelectorAll("div").find((d) => d.classList.contains("ram-picker-panel"));
  const search = panel.children.find((c) => c.tagName === "INPUT");
  search.value = "sora";
  await search.dispatch("input");
  const options = panel.querySelectorAll("div").find((d) => d.classList.contains("ram-picker-options"));
  assert.equal(options.children.length, 1);
  assert.equal(options.children[0].textContent, "sora");
});
