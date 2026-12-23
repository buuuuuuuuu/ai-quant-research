const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = readFileSync(
  path.join(__dirname, "../../src/ai_quant_assistant/web/static/market-heat.js"),
  "utf8"
);

function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return {promise, resolve, reject};
}

function makeEl(id) {
  return {
    id,
    textContent: "",
    innerHTML: "",
    value: "",
    href: "",
    hidden: false,
    disabled: false,
    inert: false,
    children: [],
    classList: {toggle() {}, add() {}, remove() {}},
    replaceChildren() { this.innerHTML = ""; this.textContent = ""; },
    setAttribute() {},
    removeAttribute() {},
    querySelector() { return null; },
    querySelectorAll() { return []; },
    addEventListener() {},
    insertAdjacentHTML() {},
    scrollIntoView() {},
  };
}

function harness(fetchImpl) {
  const elements = {};
  const byId = id => (elements[id] ??= makeEl(id));
  const noopCharts = {draw() { return {select() {}}; }, clear() {}};
  const context = vm.createContext({
    URLSearchParams,
    Date,
    console,
    fetch: fetchImpl,
    window: {WorkbenchCharts: noopCharts, location: {search: ""}},
    document: {
      getElementById: byId,
      querySelector: () => ({dataset: {demo: "0"}}),
      querySelectorAll: () => [],
      addEventListener() {},
    },
    globalThis: null,
  });
  context.globalThis = context;
  const head = source.split('  $("date").onchange')[0];
  vm.runInContext(
    `${head}
    globalThis.runLoad = load;
    globalThis.runLoadSummary = loadResearchSummary;
    globalThis.setData = d => { data = d; };
    })();`,
    context
  );
  return {context, get: key => byId("heat-" + key)};
}

function summaryPayload(date, relayRate = 40.0) {
  return {
    relay: {status: "ok", date, one_to_two_rate: relayRate, one_to_two_num: 2, one_to_two_den: 5, conflicts: 0},
    breadth: {status: "ok", date, ma20_rate: 55.0, ma20_num: 11, ma20_den: 20},
    cycle: {status: "ok", date, stage: "修复", temp_h: 35.0, calendar_verified: true},
    quality: {date, calendar_known: true, completeness_rate: 80.0, complete_count: 8, expected_count: 10, missing_count: 2},
  };
}

test("delayed old summary response does not reappear after switching date and new main request fails", async () => {
  const day1Summary = deferred();
  const day2Main = deferred();

  const {context, get} = harness(async url => {
    const u = String(url);
    if (u.includes("/summary") && u.includes("2025-12-11")) {
      const payload = await day1Summary.promise;
      return {ok: true, json: async () => payload};
    }
    if (u.includes("2025-12-12")) {
      await day2Main.promise;
      return {ok: false, status: 500, json: async () => ({detail: "boom"})};
    }
    return {ok: true, json: async () => ({dates: [], items: []})};
  });

  // Start in-flight summary for day1.
  const pDay1 = context.runLoadSummary("2025-12-11");
  assert.equal(get("sum-relay").textContent, "—");
  assert.equal(get("sum-relay-sub").textContent, "读取中…");

  // Switch to day2 while day1 summary is still pending.
  const pDay2 = context.runLoad("2025-12-12");
  // Resolve day1 summary while day2 main request is still in-flight -> MUST be ignored!
  day1Summary.resolve(summaryPayload("2025-12-11", 40.0));
  await pDay1;
  assert.equal(get("sum-relay").textContent, "—");
  assert.equal(get("sum-relay-sub").textContent, "读取中…");

  // Now fail day2 main request -> all cards MUST stay unavailable!
  day2Main.reject(new Error("网络异常"));
  await pDay2;
  for (const k of ["relay", "breadth", "cycle", "quality"]) {
    assert.equal(get("sum-" + k).textContent, "—");
    assert.equal(get("sum-" + k + "-sub").textContent, "不可用（请求失败）");
  }
});

test("delayed old summary resolving after new date failure still cannot overwrite unavailable cards", async () => {
  const day1Summary = deferred();

  const {context, get} = harness(async url => {
    const u = String(url);
    if (u.includes("/summary") && u.includes("2025-12-11")) {
      const payload = await day1Summary.promise;
      return {ok: true, json: async () => payload};
    }
    if (u.includes("2025-12-12")) {
      throw new Error("main 502");
    }
    return {ok: true, json: async () => ({dates: [], items: []})};
  });

  const pDay1 = context.runLoadSummary("2025-12-11");
  await context.runLoad("2025-12-12");
  for (const k of ["relay", "breadth", "cycle", "quality"]) {
    assert.equal(get("sum-" + k).textContent, "—");
    assert.equal(get("sum-" + k + "-sub").textContent, "不可用（请求失败）");
  }

  // day1 resolves AFTER day2 failed -> MUST NOT overwrite unavailable state!
  day1Summary.resolve(summaryPayload("2025-12-11", 66.6));
  await pDay1;
  for (const k of ["relay", "breadth", "cycle", "quality"]) {
    assert.equal(get("sum-" + k).textContent, "—");
    assert.equal(get("sum-" + k + "-sub").textContent, "不可用（请求失败）");
  }
});

test("summary failure during catch does not let late in-flight summary overwrite error state", async () => {
  const day2Summary = deferred();

  const {context, get} = harness(async url => {
    const u = String(url);
    if (u.includes("/summary")) {
      const payload = await day2Summary.promise;
      return {ok: true, json: async () => payload};
    }
    if (u.includes("/history")) {
      throw new Error("history 500");
    }
    return {
      ok: true,
      json: async () => ({
        dates: ["2025-12-12"],
        meta: {date: "2025-12-12", source: "test", counts: {}},
        industry: [],
        concept: [],
        stocks: [],
      }),
    };
  });

  await context.runLoad("2025-12-12");
  for (const k of ["relay", "breadth", "cycle", "quality"]) {
    assert.equal(get("sum-" + k).textContent, "—");
    assert.equal(get("sum-" + k + "-sub").textContent, "不可用（请求失败）");
  }

  day2Summary.resolve(summaryPayload("2025-12-12", 88.8));
  await new Promise(r => setImmediate(r));
  for (const k of ["relay", "breadth", "cycle", "quality"]) {
    assert.equal(get("sum-" + k).textContent, "—");
    assert.equal(get("sum-" + k + "-sub").textContent, "不可用（请求失败）");
  }
});
