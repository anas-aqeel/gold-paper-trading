// node dashboard_views.js <dashboard.html> <data.json>: every view of the page built as the browser builds it, from
// data.json ({"/api/<name>": body}), printed as JSON {view: html}; a view that throws reads "ERR <message>". Then
// "refresh": whether the minute's refresh reloads, with a run-time input being edited and with none.
const fs = require("fs"), vm = require("vm");
const page = fs.readFileSync(process.argv[2], "utf8");
const src = page.match(/<script nonce="\{\{NONCE\}\}">([\s\S]*?)<\/script>/)[1];
const DATA = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
const el = () => ({ content: "tok", innerHTML: "", dataset: {}, addEventListener() {}, firstChild: null,
  scrollIntoView() {} });
let fetches = 0, inputs = [], tick;
const ctx = {
  document: { querySelector: el, querySelectorAll: s => s === "#view input" ? inputs : [], createElement: el,
    body: { append() {} } },
  window: { addEventListener() {}, scrollTo() {} }, location: { hash: "" }, innerWidth: 1400,
  setInterval: f => { tick = f; }, setTimeout() {},
  fetch: async u => (fetches++, { ok: u in DATA, json: async () => DATA[u] ?? { error: "no " + u } }),
};
vm.createContext(ctx);
vm.runInContext(src, ctx);
(async () => {
  const run = decodeURIComponent(Object.keys(DATA).find(u => /^\/api\/runs\/[^/]+$/.test(u)).slice(10)), out = {};
  const views = { now: "vNow()", account: "vAccount()", prices: "vPrices()", specialists: "vSpecialists()",
    runs: "vRuns()", health: "vHealth()", schedule: "vSchedule()", run: `vRun(${JSON.stringify(run)})`,
    report: `vReport(${JSON.stringify(run)})` };
  for (const [k, f] of Object.entries(views)) {
    try { out[k] = await vm.runInContext(f, ctx); } catch (e) { out[k] = "ERR " + e.message; }
  }
  const reloads = edited => {
    inputs = [{ value: edited ? "14:00" : "12:00", defaultValue: "12:00" }];
    const n = fetches;
    tick();
    return fetches > n;
  };
  out.refresh = { edited: reloads(true), idle: reloads(false) };
  process.stdout.write(JSON.stringify(out));
})();
