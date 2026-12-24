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

function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return {promise, resolve, reject};
}

function makeFixturePayload(dateStr, ws, we, stateOverrides = {}) {
  return {
    date: dateStr,
    dates: ["2025-10-15", "2025-12-19"],
    history: [],
    samples: [],
    industry_breadth: {rows: [], up_count: 0, total_count: 0},
    backfill_plan: {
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
    },
    backfill_state: {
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
      ...stateOverrides,
    },
  };
}

test("slow date switch immediately disables all three buttons and blocks stale POSTs", async () => {
  const slowOld = deferred();
  const posted = [];
  const {get} = harness(async (url, opts) => {
    const u = String(url);
    if (opts && opts.method === "POST") {
      posted.push(JSON.parse(opts.body));
      return {ok: true, json: async () => ({})};
    }
    if (u.includes("day=2025-10-15")) {
      const data = await slowOld.promise;
      return {ok: true, json: async () => data};
    }
    return {
      ok: true,
      json: async () => makeFixturePayload("2025-12-19", "2025-01-02", "2025-12-19"),
    };
  });

  await new Promise(r => setImmediate(r));
  assert.equal(get("backfill-btn").disabled, false);
  assert.equal(get("backfill-run").disabled, false);
  assert.equal(get("backfill-retry").disabled, false);

  // Start slow load for 2025-10-15 -> ALL 3 buttons disabled IMMEDIATELY!
  get("date").value = "2025-10-15";
  const pendingLoad = get("date").onchange();
  assert.equal(get("backfill-btn").disabled, true);
  assert.equal(get("backfill-run").disabled, true);
  assert.equal(get("backfill-retry").disabled, true);

  // Attempting to click any button while loading MUST NOT fire a POST using old payload.
  get("backfill-btn").onclick();
  get("backfill-run").onclick();
  get("backfill-retry").onclick();
  await new Promise(r => setImmediate(r));
  assert.equal(posted.length, 0);

  // Resolve slow load -> buttons recompute strictly for 2025-10-15 (confirm enabled, run/retry disabled due to mismatch).
  slowOld.resolve(makeFixturePayload("2025-10-15", "2024-10-20", "2025-10-15"));
  await pendingLoad;
  assert.equal(get("backfill-btn").disabled, false);
  assert.equal(get("backfill-run").disabled, true);
  assert.equal(get("backfill-retry").disabled, true);
});

test("failed date load keeps all three buttons disabled and never reuses old payload", async () => {
  const posted = [];
  const {get} = harness(async (url, opts) => {
    const u = String(url);
    if (opts && opts.method === "POST") {
      posted.push(JSON.parse(opts.body));
      return {ok: true, json: async () => ({})};
    }
    if (u.includes("day=2025-10-15")) {
      throw new Error("加载失败 500");
    }
    return {
      ok: true,
      json: async () => makeFixturePayload("2025-12-19", "2025-01-02", "2025-12-19"),
    };
  });

  await new Promise(r => setImmediate(r));
  assert.equal(get("backfill-btn").disabled, false);
  assert.equal(get("backfill-run").disabled, false);
  assert.equal(get("backfill-retry").disabled, false);

  get("date").value = "2025-10-15";
  await get("date").onchange();
  await new Promise(r => setImmediate(r));
  assert.match(get("error").textContent, /加载失败 500/);
  assert.equal(get("backfill-btn").disabled, true);
  assert.equal(get("backfill-run").disabled, true);
  assert.equal(get("backfill-retry").disabled, true);

  // Even programmatic invocation MUST NOT use old 2025-12-19 payload.
  get("backfill-btn").onclick();
  get("backfill-run").onclick();
  get("backfill-retry").onclick();
  await new Promise(r => setImmediate(r));
  assert.equal(posted.length, 0);
});

test("delayed old POST response or error cannot overwrite new date plan, state, message, or buttons", async () => {
  const delayedPost = deferred();
  const delayedErrPost = deferred();
  let postCount = 0;

  const {get} = harness(async (url, opts) => {
    const u = String(url);
    if (opts && opts.method === "POST") {
      postCount++;
      if (postCount === 1) {
        const res = await delayedPost.promise;
        return {ok: true, json: async () => res};
      }
      await delayedErrPost.promise;
      throw new Error("OLD_POST_ERR");
    }
    if (u.includes("day=2025-10-15")) {
      return {
        ok: true,
        json: async () => makeFixturePayload("2025-10-15", "2024-10-20", "2025-10-15"),
      };
    }
    return {
      ok: true,
      json: async () => makeFixturePayload("2025-12-19", "2025-01-02", "2025-12-19"),
    };
  });

  await new Promise(r => setImmediate(r));
  // Fire POST on 2025-12-19, leave it pending.
  get("backfill-run").onclick();
  await new Promise(r => setImmediate(r));
  assert.equal(postCount, 1);

  // Switch to 2025-10-15 (mismatched window -> run/retry disabled).
  get("date").value = "2025-10-15";
  await get("date").onchange();
  await new Promise(r => setImmediate(r));
  assert.match(get("plan").innerHTML, /2024-10-20 ~ 2025-10-15/);
  assert.equal(get("backfill-run").disabled, true);
  assert.equal(get("backfill-retry").disabled, true);

  // Now resolve delayed old POST from 2025-12-19 -> MUST be ignored completely!
  delayedPost.resolve({
    status: "complete",
    executed: true,
    message: "OLD_DATE_POST_MSG",
    plan: makeFixturePayload("2025-12-19", "2025-01-02", "2025-12-19").backfill_plan,
    state: makeFixturePayload("2025-12-19", "2025-01-02", "2025-12-19", {
      status: "complete",
      completed_count: 12,
      pending_count: 0,
      failed_count: 0,
    }).backfill_state,
  });
  await new Promise(r => setImmediate(r));
  assert.equal(get("backfill-msg").textContent, "");
  assert.match(get("plan").innerHTML, /2024-10-20 ~ 2025-10-15/);
  assert.match(get("backfill-progress").textContent, /不一致/);
  assert.equal(get("backfill-run").disabled, true);
  assert.equal(get("backfill-retry").disabled, true);

  // Also verify delayed POST error from old date cannot clobber error text on new date.
  get("date").value = "2025-12-19";
  await get("date").onchange();
  await new Promise(r => setImmediate(r));
  get("backfill-run").onclick();
  await new Promise(r => setImmediate(r));
  assert.equal(postCount, 2);

  get("date").value = "2025-10-15";
  await get("date").onchange();
  await new Promise(r => setImmediate(r));
  delayedErrPost.reject(new Error("OLD_POST_ERR"));
  await new Promise(r => setImmediate(r));
  assert.equal(get("error").textContent, "");
});

test("unconfirmed backfill plan keeps execute button disabled with confirm guidance", async () => {
  const {get} = harness(async () => ({
    ok: true,
    json: async () => ({
      date: "2026-12-23",
      dates: ["2026-12-23"],
      coverage: 0.2,
      coverage_status: "insufficient_sample",
      coverage_label: "样本不足",
      coverage_note: "覆盖率 0.2% < 70%，样本不足，不可代表全市场广度。",
      benchmark_note: "本地沪深300基准日线截至 2026-12-22，所选交易日 2026-12-23 尚未同步。",
      history: [],
      samples: [],
      ma20: {numerator: 8, denominator: 13, rate: 61.5, coverage: 0.2, coverage_status: "insufficient_sample", coverage_label: "样本不足"},
      industry_breadth: {rows: [], up_count: 0, total_count: 0},
      backfill_plan: {
        mode: "incremental",
        price_basis: "qfq",
        available_days: 252,
        target_days: 252,
        security_count: 5591,
        covered_security_count: 13,
        uncovered_security_count: 5578,
        window_start: "2025-12-10",
        window_end: "2026-12-23",
        status: "ready",
        can_execute: true,
      },
      backfill_state: {status: "idle", confirmed: false, mode: "incremental", batch_size: 50, total_symbols: 0, completed_count: 0, pending_count: 0, failed_count: 0, remaining_batches: 0},
    }),
  }));

  await new Promise(r => setImmediate(r));
  assert.equal(get("backfill-btn").disabled, false);
  assert.equal(get("backfill-run").disabled, true);
  assert.match(get("backfill-progress").textContent, /确认补齐计划/);
  assert.match(get("kpis").innerHTML, /样本不足/);
  assert.match(get("note").textContent, /2026-12-22/);
});

test("coverage progress panel uses backend coverage_status/coverage_label at 69.987% and 89.984% boundaries", async () => {
  const mkPayload = (ma20Cov, ma20Status, ma20Label, ma60Cov, ma60Status, ma60Label) => ({
    date: "2026-12-23",
    dates: ["2026-12-23"],
    history: [],
    samples: [],
    ma20: {numerator: 100, denominator: 140, rate: 71.4, coverage: ma20Cov, coverage_status: ma20Status, coverage_label: ma20Label},
    ma60: {numerator: 100, denominator: 140, rate: 71.4, coverage: ma60Cov, coverage_status: ma60Status, coverage_label: ma60Label},
    low60: {count: 5, denominator: 140, rate: 3.6, coverage: 69.987, coverage_status: "insufficient_sample", coverage_label: "样本不足"},
    high252: {count: 3, denominator: 140, rate: 2.1, coverage: 89.984, coverage_status: "low_coverage", coverage_label: "覆盖不足"},
    industry_breadth: {rows: [], up_count: 0, total_count: 0},
    backfill_plan: {mode: "incremental", price_basis: "qfq", available_days: 252, target_days: 252, security_count: 1000, covered_security_count: 700, uncovered_security_count: 300, status: "ready", can_execute: true},
    backfill_state: {status: "partial", confirmed: true, mode: "incremental", batch_size: 50, total_symbols: 10, completed_count: 7, skipped_count: 1, failed_count: 1, exhausted_count: 1, pending_count: 0, remaining_batches: 0, failed_details: [{symbol: "600003", classification: "api_failure", error: "timeout (1/1)", retryable: false, exhausted: true}]},
  });

  // 69.987% rounds to 70.0% on display, yet backend marks insufficient_sample -> MUST render 样本不足!
  const h1 = harness(async () => ({
    ok: true,
    json: async () => mkPayload(69.987, "insufficient_sample", "样本不足", 89.984, "low_coverage", "覆盖不足"),
  }));
  await new Promise(r => setImmediate(r));
  assert.match(h1.get("cov-metrics").innerHTML, /70\.0%<\/strong><small>样本不足<\/small>/);
  assert.match(h1.get("cov-metrics").innerHTML, /90\.0%<\/strong><small>覆盖不足<\/small>/);
  assert.match(h1.get("cov-overall-badge").textContent, /70\.0%（样本不足）/);
  assert.match(h1.get("cov-detail").textContent, /成功 7 · 跳过 1 · 失败 1 · 重试耗尽 1/);
  assert.match(h1.get("backfill-progress").textContent, /重试耗尽 1 只/);
  assert.match(h1.get("cov-failures").innerHTML, /否（已达上限）/);

  // 89.984% rounds to 90.0% on display, yet backend marks low_coverage -> MUST render 覆盖不足 (NOT 覆盖充足)!
  const h2 = harness(async () => ({
    ok: true,
    json: async () => mkPayload(89.984, "low_coverage", "覆盖不足", 90.0, "sufficient", "覆盖充足"),
  }));
  await new Promise(r => setImmediate(r));
  assert.match(h2.get("cov-metrics").innerHTML, /90\.0%<\/strong><small>覆盖不足<\/small>/);
  assert.match(h2.get("cov-metrics").innerHTML, /90\.0%<\/strong><small>覆盖充足<\/small>/);
  assert.match(h2.get("cov-overall-badge").textContent, /90\.0%（覆盖不足）/);
});

test("background_error persists after auto-refresh load when background job stops with error", async () => {
  let scheduled = null;
  const origSetTimeout = global.setTimeout;
  const origClearTimeout = global.clearTimeout;
  const elements = {};
  const byId = id => (elements[id] ??= makeEl(id));
  const root = byId("hb-root");
  root.dataset = {demo: "0", day: ""};
  byId("hb-sync-mode").value = "incremental";
  byId("hb-batch-size").value = "50";
  byId("hb-allow-net").checked = true;
  let loadCalls = 0;
  const context = vm.createContext({
    URLSearchParams,
    Option: function(t, v) { return {text: t, value: v}; },
    confirm: () => true,
    console,
    setTimeout: fn => { scheduled = fn; return 1; },
    clearTimeout: () => { scheduled = null; },
    fetch: async url => {
      const u = String(url);
      if (u.includes("/backfill/status")) {
        return {
          ok: true,
          json: async () => ({
            background_running: false,
            pause_requested: false,
            background_error: "磁盘空间不足，已终止后台任务",
            state: {status: "partial", confirmed: true, mode: "incremental", batch_size: 50, total_symbols: 10, completed_count: 2, pending_count: 8, failed_count: 0, exhausted_count: 0, remaining_batches: 1},
          }),
        };
      }
      loadCalls++;
      return {
        ok: true,
        json: async () => ({
          date: "2026-12-23",
          dates: ["2026-12-23"],
          history: [],
          samples: [],
          industry_breadth: {rows: [], up_count: 0, total_count: 0},
          backfill_background_running: loadCalls === 1,
          backfill_plan: {mode: "incremental", price_basis: "qfq", available_days: 200, target_days: 252, security_count: 10, covered_security_count: 2, uncovered_security_count: 8, status: "ready"},
          backfill_state: {status: loadCalls === 1 ? "running" : "partial", confirmed: true, mode: "incremental", batch_size: 50, total_symbols: 10, completed_count: 2, pending_count: 8, failed_count: 0, exhausted_count: 0, remaining_batches: 1},
        }),
      };
    },
    window: {WorkbenchCharts: {draw() {}, clear() {}}},
    document: {getElementById: byId, activeElement: null, querySelector: () => root},
  });
  vm.runInContext(source, context);
  await new Promise(r => setImmediate(r));
  assert.equal(typeof scheduled, "function");
  await scheduled();
  await new Promise(r => setImmediate(r));
  assert.equal(loadCalls, 2);
  assert.match(byId("hb-error").textContent, /后台补齐异常：磁盘空间不足，已终止后台任务/);
  assert.equal(origSetTimeout, global.setTimeout);
  assert.equal(origClearTimeout, global.clearTimeout);
});

test("queue done with skipped or uncovered securities never displays complete", async () => {
  const {get} = harness(async () => ({
    ok: true,
    json: async () => ({
      date: "2026-12-23",
      dates: ["2026-12-23"],
      history: [],
      samples: [],
      industry_breadth: {rows: [], up_count: 0, total_count: 0},
      backfill_plan: {
        mode: "incremental",
        price_basis: "qfq",
        available_days: 252,
        target_days: 252,
        security_count: 2,
        covered_security_count: 1,
        uncovered_security_count: 1,
        window_start: "2026-12-14",
        window_end: "2026-12-18",
        status: "ready",
        can_execute: true,
      },
      backfill_state: {
        status: "partial",
        confirmed: true,
        mode: "incremental",
        batch_size: 10,
        total_symbols: 2,
        completed_count: 1,
        pending_count: 0,
        skipped_count: 1,
        skipped_reason_counts: {no_data: 1},
        failed_count: 0,
        exhausted_count: 0,
        remaining_batches: 0,
      },
    }),
  }));
  await new Promise(r => setImmediate(r));
  assert.match(get("backfill-progress").textContent, /队列部分完成\/有未覆盖项/);
  assert.match(get("backfill-progress").textContent, /队列已执行完毕，但仍有未覆盖项（实际未覆盖 1 只）/);
  assert.doesNotMatch(get("backfill-progress").textContent, /断点状态：已完成/);
});

test("page never displays 已完成 alongside 仍有未覆盖项 even if checkpoint status is stale complete", async () => {
  const {get} = harness(async () => ({
    ok: true,
    json: async () => ({
      date: "2026-12-18",
      dates: ["2026-12-18"],
      history: [],
      samples: [],
      industry_breadth: {rows: [], up_count: 0, total_count: 0},
      backfill_plan: {
        mode: "incremental",
        price_basis: "qfq",
        available_days: 252,
        target_days: 252,
        security_count: 2,
        covered_security_count: 1,
        uncovered_security_count: 1,
        window_start: "2025-12-01",
        window_end: "2026-12-18",
        status: "ready",
        can_execute: true,
      },
      backfill_state: {
        status: "complete",
        queue_done: true,
        all_covered: false,
        uncovered_security_count: 1,
        confirmed: true,
        mode: "incremental",
        batch_size: 10,
        total_symbols: 2,
        completed_count: 2,
        pending_count: 0,
        skipped_count: 0,
        failed_count: 0,
        exhausted_count: 0,
        remaining_batches: 0,
      },
    }),
  }));
  await new Promise(r => setImmediate(r));
  const txt = get("backfill-progress").textContent;
  assert.match(txt, /队列部分完成\/有未覆盖项/);
  assert.match(txt, /仍有未覆盖项（实际未覆盖 1 只）/);
  assert.doesNotMatch(txt, /断点状态：已完成/);
  assert.equal(get("backfill-run").disabled, false);
});


