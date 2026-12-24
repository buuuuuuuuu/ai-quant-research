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

test("homepage summary shows 样本不足 when breadth coverage < 70% and labels independent latest ops status", async () => {
  const qLabel = {textContent: "数据质量 →"};
  const {context, get} = harness(async () => ({
    ok: true,
    headers: {get: name => (name.toLowerCase() === "content-type" ? "application/json" : null)},
    json: async () => ({
      relay: {status: "ok", date: "2026-12-22", one_to_two_rate: 25.0, one_to_two_num: 1, one_to_two_den: 4, conflicts: 0},
      breadth: {status: "insufficient_sample", date: "2026-12-22", ma20_rate: 61.5, ma20_num: 8, ma20_den: 13, target_count: 5591, coverage: 0.2, coverage_status: "insufficient_sample"},
      cycle: {status: "ok", date: "2026-12-22", stage: "观察中", temp_h: null, calendar_verified: true},
      quality: {date: "2026-12-23", latest_date: "2026-12-23", selected_day: "2026-12-22", selected_day_status: "partial", cutoff_differs_from_selected: true, calendar_known: true, completeness_rate: 0.0, complete_count: 0, expected_count: 4, missing_count: 0},
    }),
  }));
  get("card-quality").querySelector = () => qLabel;

  await context.runLoadSummary("2026-12-22");
  assert.equal(get("sum-breadth").textContent, "样本不足");
  assert.match(get("sum-breadth-sub").textContent, /13\/5591/);
  assert.match(get("sum-breadth-sub").textContent, /<70%/);
  assert.equal(qLabel.textContent, "最新运维状态 →");
  assert.match(get("sum-quality-sub").textContent, /截至 2026-12-23/);
  assert.match(get("sum-quality-sub").textContent, /所选日：部分/);
});

