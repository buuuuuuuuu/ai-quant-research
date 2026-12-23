const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = readFileSync(
  path.join(__dirname, "../../src/ai_quant_assistant/web/static/heat-breadth.js"),
  "utf8"
);

function makeEl(id) {
  return {
    id,
    textContent: "",
    innerHTML: "",
    value: "",
    checked: false,
    hidden: false,
    disabled: false,
    dataset: {},
    children: [],
    replaceChildren() { this.children = []; },
    setAttribute() {},
    onclick: null,
    onchange: null,
  };
}

function harness(fetchImpl) {
  const elements = {};
  const byId = id => (elements[id] ??= makeEl(id));
  const root = byId("hb-root");
  root.dataset = {demo: "0", day: ""};
  byId("hb-sync-mode").value = "incremental";
  byId("hb-batch-size").value = "50";
  byId("hb-allow-net").checked = true;
  const noopCharts = {draw() {}, clear() {}};
  const context = vm.createContext({
    URLSearchParams,
    Option: function(t, v) { return {text: t, value: v}; },
    confirm: () => true,
    console,
    fetch: fetchImpl,
    window: {WorkbenchCharts: noopCharts},
    document: {
      getElementById: byId,
      activeElement: null,
      querySelector: () => root,
    },
  });
  vm.runInContext(source, context);
  return {get: k => byId("hb-" + k), el: byId};
}

test("backfill button disables on incremental complete, enables on resync, and forwards plan window", async () => {
  const posted = [];
  const basePlan = {
    mode: "incremental",
    price_basis: "qfq",
    source: "本地 published_daily_bar JOIN security_master",
    available_days: 200,
    target_days: 252,
    security_count: 2,
    covered_security_count: 1,
    uncovered_security_count: 1,
    window_start: "2025-12-01",
    window_end: "2026-12-22",
    estimated_rows: 52,
    estimated_disk_mb: 0.1,
    estimated_batches: 1,
    estimated_peak_ram_mb: 128,
    status: "ready",
    can_execute: true,
    note: "待补 1 只",
  };

  const {get} = harness(async (url, opts) => {
    const u = String(url);
    if (opts && opts.method === "POST") {
      const body = JSON.parse(opts.body);
      posted.push(body);
      return {
        ok: true,
        json: async () => ({
          status: "complete",
          executed: false,
          message: "核对后全部覆盖，无需执行下载。",
          plan: {...basePlan, covered_security_count: 2, uncovered_security_count: 0, status: "complete", can_execute: false},
          state: {status: "complete", confirmed: true, mode: "incremental", batch_size: 50, total_symbols: 1, completed_count: 1, pending_count: 0, failed_count: 0, remaining_batches: 0},
        }),
      };
    }
    if (u.includes("/api/v1/market-heat/breadth")) {
      return {
        ok: true,
        json: async () => ({
          date: "2026-12-22",
          dates: ["2026-12-22"],
          history: [],
          samples: [],
          industry_breadth: {rows: [], up_count: 0, total_count: 0},
          backfill_plan: basePlan,
          backfill_state: {status: "planned", confirmed: true, mode: "incremental", batch_size: 50, total_symbols: 1, completed_count: 0, pending_count: 1, failed_count: 0, remaining_batches: 1},
        }),
      };
    }
    return {ok: true, json: async () => ({})};
  });

  await new Promise(r => setImmediate(r));
  assert.match(get("plan").innerHTML, /2025-12-01 ~ 2026-12-22/);
  assert.equal(get("backfill-run").disabled, false);

  // Trigger execute -> backend returns executed=false, status=complete -> run button MUST disable!
  await get("backfill-run").onclick();
  await new Promise(r => setImmediate(r));
  assert.equal(posted.length, 1);
  assert.equal(posted[0].start_date, "2025-12-01");
  assert.equal(posted[0].end_date, "2026-12-22");
  assert.equal(posted[0].target_days, 252);
  assert.equal(get("backfill-run").disabled, true);
  assert.equal(get("backfill-retry").hidden, true);

  // Switching to resync re-enables the button; switching back to incremental disables it again.
  get("sync-mode").value = "resync";
  get("sync-mode").onchange();
  assert.equal(get("backfill-run").disabled, false);

  get("sync-mode").value = "incremental";
  get("sync-mode").onchange();
  assert.equal(get("backfill-run").disabled, true);
});

test("switching historical date to mismatched window disables run and retry buttons with re-confirm hint", async () => {
  const confirmedState = {
    status: "partial",
    confirmed: true,
    mode: "incremental",
    batch_size: 10,
    target_days: 252,
    start_date: "2025-01-02",
    end_date: "2025-12-19",
    total_symbols: 12,
    completed_count: 9,
    pending_count: 2,
    failed_count: 1,
    failed_partition_count: 1,
    remaining_batches: 1,
    retry_batches: 1,
  };
  const makePlan = (ws, we) => ({
    mode: "incremental",
    price_basis: "qfq",
    source: "本地 published_daily_bar JOIN security_master",
    available_days: 200,
    target_days: 252,
    security_count: 12,
    covered_security_count: 0,
    uncovered_security_count: 12,
    window_start: ws,
    window_end: we,
    estimated_rows: 624,
    estimated_disk_mb: 0.1,
    estimated_batches: 2,
    estimated_peak_ram_mb: 128,
    status: "ready",
    can_execute: true,
    note: "待补 12 只",
  });

  const {get} = harness(async url => {
    const u = String(url);
    const isOld = u.includes("day=2025-10-15");
    return {
      ok: true,
      json: async () => ({
        date: isOld ? "2025-10-15" : "2025-12-19",
        dates: ["2025-10-15", "2025-12-19"],
        history: [],
        samples: [],
        industry_breadth: {rows: [], up_count: 0, total_count: 0},
        backfill_plan: isOld
          ? makePlan("2024-10-20", "2025-10-15")
          : makePlan("2025-01-02", "2025-12-19"),
        backfill_state: confirmedState,
      }),
    };
  });

  await new Promise(r => setImmediate(r));
  // Matching window -> both run and retry enabled!
  assert.equal(get("backfill-run").disabled, false);
  assert.equal(get("backfill-retry").hidden, false);
  assert.equal(get("backfill-retry").disabled, false);
  assert.doesNotMatch(get("backfill-progress").textContent, /不一致/);

  // Switch date to historical day whose window differs from confirmed checkpoint!
  get("date").value = "2025-10-15";
  await get("date").onchange();
  await new Promise(r => setImmediate(r));
  assert.equal(get("backfill-run").disabled, true);
  assert.equal(get("backfill-retry").hidden, false);
  assert.equal(get("backfill-retry").disabled, true);
  assert.match(get("backfill-progress").textContent, /不一致.*重新点击「确认补齐计划」/);

  // Switch back to confirmed date -> both buttons re-enabled!
  get("date").value = "2025-12-19";
  await get("date").onchange();
  await new Promise(r => setImmediate(r));
  assert.equal(get("backfill-run").disabled, false);
  assert.equal(get("backfill-retry").disabled, false);
  assert.doesNotMatch(get("backfill-progress").textContent, /不一致/);
});

