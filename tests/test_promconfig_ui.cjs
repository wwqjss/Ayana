/* Probe target form: toggle the probe fields and carry the probe payload through the add API. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const root = path.resolve(__dirname, "..");
const source = fs.readFileSync(path.join(root, "ayana/static/app.js"), "utf8");
const html = fs.readFileSync(path.join(root, "ayana/static/index.html"), "utf8");

class Element {
  constructor(tag) {
    this.tagName = tag.toUpperCase(); this.children = []; this.listeners = {};
    this.className = ""; this.value = ""; this.checked = false; this.hidden = false;
    this.placeholder = "";
    this.classList = {
      add: (...names) => { this.className = [...new Set([...this.className.split(" "), ...names])].join(" "); },
      remove: (...names) => { this.className = this.className.split(" ").filter((name) => !names.includes(name)).join(" "); },
      contains: (name) => this.className.split(" ").includes(name),
    };
  }
  set textContent(text) { this.children = []; }
  get textContent() { return this.children.map((child) => child.textContent).join(""); }
  addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener); }
  async dispatch(type) { for (const listener of this.listeners[type] || []) await listener({ target: this }); }
  async click() { await this.dispatch("click"); }
  appendChild(child) { this.children.push(child); return child; }
}

function environment() {
  const nodes = new Map(), calls = [];
  const create = (id, tag = "input") => { const node = new Element(tag); node.id = id; nodes.set(id, node); return node; };
  for (const id of ["pc-target-addr", "pc-target-asset", "pc-target-exporter", "pc-target-module", "pc-target-job"]) create(id);
  create("pc-target-probe");
  create("pc-probe-fields").hidden = true; // index.html ships the row hidden
  create("pc-target-add", "button");
  const context = vm.createContext({
    console,
    document: {
      createElement: (tag) => new Element(tag),
      createTextNode: (text) => ({ textContent: text }),
      getElementById: (id) => nodes.get(id) || null,
    },
    $: (id) => nodes.get(id) || null,
    on: (id, type, listener) => nodes.get(id)?.addEventListener(type, listener),
    api: async (url, options = {}) => {
      calls.push({ url, method: options.method || "GET", body: options.body ? JSON.parse(options.body) : null });
      return { ok: true };
    },
    alert: () => {},
    renderPromConfig: () => { calls.push({ url: "renderPromConfig" }); },
  });
  const cut = (start, end) => {
    const from = source.indexOf(start);
    assert.ok(from >= 0, start);
    const to = source.indexOf(end, from);
    assert.ok(to > from, end);
    return source.slice(from, to);
  };
  vm.runInContext(cut('on("pc-target-probe", "change"', "/* ---- 业务检查"), context);
  return { nodes, calls };
}

const tests = [];
const test = (name, run) => tests.push({ name, run });

test("the add-target form exposes probe fields wired to the probe toggle", () => {
  for (const id of ["pc-target-probe", "pc-probe-fields", "pc-target-exporter", "pc-target-module", "pc-target-job"]) {
    assert.ok(html.includes('id="' + id + '"'), "missing " + id);
  }
  assert.ok(/id="pc-probe-fields" hidden/.test(html), "probe fields should start hidden");
});

test("toggling HTTP probe reveals the probe fields and swaps the address hint", async () => {
  const env = environment();
  const toggle = env.nodes.get("pc-target-probe"), fields = env.nodes.get("pc-probe-fields"), addr = env.nodes.get("pc-target-addr");
  assert.equal(fields.hidden, true);
  toggle.checked = true;
  await toggle.dispatch("change");
  assert.equal(fields.hidden, false);
  assert.ok(addr.placeholder.includes("https://"));
  toggle.checked = false;
  await toggle.dispatch("change");
  assert.equal(fields.hidden, true);
  assert.ok(addr.placeholder.includes("9100"));
});

test("adding a probe target sends the probe payload through the targets API", async () => {
  const env = environment();
  env.nodes.get("pc-target-probe").checked = true;
  env.nodes.get("pc-target-addr").value = "https://www.hctdelec.com";
  env.nodes.get("pc-target-asset").value = "e-waf";
  env.nodes.get("pc-target-exporter").value = "101.37.166.214:9115";
  env.nodes.get("pc-target-module").value = "http_2xx";
  env.nodes.get("pc-target-job").value = "site-probe";
  await env.nodes.get("pc-target-add").click();
  const call = env.calls.find((item) => item.url === "/api/promconfig/targets");
  assert.ok(call, "targets API was not called");
  assert.equal(call.method, "POST");
  assert.deepEqual(call.body, {
    address: "https://www.hctdelec.com",
    labels: { asset: "e-waf" },
    probe: { exporter: "101.37.166.214:9115", module: "http_2xx", job_name: "site-probe" },
  });
});

test("empty optional probe fields stay out of the payload", async () => {
  const env = environment();
  env.nodes.get("pc-target-probe").checked = true;
  env.nodes.get("pc-target-addr").value = "https://ai.hctdelec.com";
  env.nodes.get("pc-target-exporter").value = "101.37.166.214:9115";
  await env.nodes.get("pc-target-add").click();
  const call = env.calls.find((item) => item.url === "/api/promconfig/targets");
  assert.deepEqual(call.body, {
    address: "https://ai.hctdelec.com",
    labels: {},
    probe: { exporter: "101.37.166.214:9115" },
  });
});

test("unchecked toggle keeps the plain node target path", async () => {
  const env = environment();
  env.nodes.get("pc-target-addr").value = "10.0.0.5:9100";
  env.nodes.get("pc-target-asset").value = "web-01";
  await env.nodes.get("pc-target-add").click();
  const call = env.calls.find((item) => item.url === "/api/promconfig/targets");
  assert.deepEqual(call.body, { address: "10.0.0.5:9100", labels: { asset: "web-01" } });
  assert.ok(!("probe" in call.body));
});

(async () => {
  let failed = 0;
  for (const { name, run } of tests) {
    try {
      await run();
      console.log("PASS " + name);
    } catch (error) {
      failed++;
      console.log("FAIL " + name + "\n  " + error.message);
    }
  }
  console.log(failed ? failed + "/" + tests.length + " probe form checks failed" : tests.length + "/" + tests.length + " probe form checks passed");
  process.exit(failed ? 1 : 0);
})();
