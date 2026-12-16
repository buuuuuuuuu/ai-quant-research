/* Bounded reads, explicit parameter copying, and the existing execution APIs. */
const RunCenterUI = (() => {
  let catalog = { factors: {}, enums: {}, fields: {} };
  if (typeof document !== "undefined") {
    const raw = document.getElementById("center-catalog")?.textContent;
    if (raw) catalog = JSON.parse(raw);
  }
  let displayNames = {};
  let displayNameSource = "historical_unrecorded";
  let priceDismissBound = false;
  let activePriceDismiss = null;

  const mods =
    (typeof globalThis !== "undefined" && globalThis.RunCenterModules) ||
    (typeof window !== "undefined" && window.RunCenterModules) ||
    {};
  const createRunCenterFormat =
    mods.createRunCenterFormat ||
    (typeof require === "function" &&
      require("./run-center-format.js").createRunCenterFormat);
  const createRunCenterForms =
    mods.createRunCenterForms ||
    (typeof require === "function" &&
      require("./run-center-forms.js").createRunCenterForms);
  const createRunCenterViews =
    mods.createRunCenterViews ||
    (typeof require === "function" &&
      require("./run-center-views.js").createRunCenterViews);

  const fmt = createRunCenterFormat({
    catalog,
    getDisplayNames: () => displayNames,
  });
  const forms = createRunCenterForms({ catalog, fmt });
  const views = createRunCenterViews({ catalog, fmt, forms });

  const {
    esc,
    known,
    labels,
    finite,
    amount,
    stockLabel,
    percent,
    factorName,
    enumName,
    strategyName,
    display,
    titles,
    termHelp,
    wireTermHelp,
  } = fmt;
  const {
    ruleText,
    factorRow,
    candidateFactorRow,
    signalRuleRow,
    dailyTemplates,
    dailySignalIssues,
    validateDailySignal,
    dailySignalSummary,
    field,
    readParams,
    restoreDataPlanConfiguration,
    normalizedParameterIdentity,
  } = forms;
  const {
    scope,
    table,
    renderValue,
    preflightProblems,
    preflightAction,
    preflightBlockingGroups,
    renderPreflight,
    dailySignalTimeline,
    sizingReference,
    renderDailyTimeline,
    navDayCard,
    dailyResultView,
    renderAccountOverview,
    renderTrustSummary,
    renderExecutedTrades,
    renderFinalPositions,
    renderUnfilledOrders,
    renderDailyAccounts,
    renderAuditSummary,
    renderReproducibility,
    priceFieldName,
    priceChartData,
    renderPriceDayPreview,
    renderSavedRuleEvidence,
    renderPriceDayDetail,
    nearestPriceDateIndex,
    resultSections,
    dataPlanExecutionSummary,
    dataPlanOutcome,
    dataPlanOutcomeNotice,
    gapVerificationActive,
    officialEvidenceUrl,
    renderOfficialGapEvidence,
    renderGapEvidenceAttempts,
    renderGapVerification,
    renderDataPlan,
  } = views;

  async function get(url, options = {}) {
    const r = await fetch(url, options);
    if (r.status === 401) {
      location.assign(
        "/login?next=" +
          encodeURIComponent(location.pathname + location.search),
      );
      throw Error("登录已过期");
    }
    const p = await r.json();
    if (!r.ok) {
      const detail = p.detail;
      if (Array.isArray(detail)) {
        const messages = detail.map((item) => {
          const fieldName = (item.loc || [])
            .filter((part) => !["body", "parameters"].includes(part))
            .join(" → ");
          return `${fieldName ? fieldName + "：" : ""}${String(item.msg || "参数不合法").replace(/^Value error,\s*/, "")}`;
        });
        throw Error(messages.join("；"));
      }
      throw Error(
        typeof detail === "string" ? detail : JSON.stringify(detail || p),
      );
    }
    return p;
  }
  if (typeof module !== "undefined")
    module.exports = {
      table,
      scope,
      renderValue,
      renderPreflight,
      preflightProblems,
      preflightBlockingGroups,
      field,
      readParams,
      factorRow,
      candidateFactorRow,
      signalRuleRow,
      ruleText,
      dailyTemplates,
      dailySignalIssues,
      validateDailySignal,
      dailySignalSummary,
      dailySignalTimeline,
      renderDailyTimeline,
      termHelp,
      navDayCard,
      dailyResultView,
      renderAccountOverview,
      renderTrustSummary,
      renderExecutedTrades,
      renderFinalPositions,
      renderUnfilledOrders,
      renderDailyAccounts,
      renderAuditSummary,
      renderReproducibility,
      priceChartData,
      renderPriceDayPreview,
      renderPriceDayDetail,
      nearestPriceDateIndex,
      factorName,
      strategyName,
      display,
      resultSections,
      dataPlanExecutionSummary,
      dataPlanOutcome,
      dataPlanOutcomeNotice,
      gapVerificationActive,
      renderGapVerification,
      renderDataPlan,
      restoreDataPlanConfiguration,
      normalizedParameterIdentity,
      parameterDifferences,
    };
  if (typeof document === "undefined") return {};
  const $ = (id) => document.getElementById(id);
  let sequence = 0,
    page = 1,
    total = 0,
    busy = false,
    submitted = false,
    copy = null,
    checked = null,
    dataPlan = null,
    planSequence = 0,
    planPolls = 0,
    planTimer = null,
    submittedTaskId = null,
    submittedTaskPolls = 0,
    submittedTaskTimer = null,
    scopeAdjustment = null;
  function moveTo(element, { focus = true, scroll = true } = {}) {
    if (!element) return;
    if (scroll) element.scrollIntoView?.({ behavior: "smooth", block: "center" });
    if (focus) element.focus?.({ preventScroll: true });
  }
  function showFeedback(id, message, { focus = false, scroll = false, tone = "error" } = {}) {
    const element = $(id);
    if (!element) return false;
    element.textContent = message || "";
    const base = id === "center-action-feedback" ? "action-feedback" : id === "center-task-feedback" ? "task-feedback" : (element.className || "").replace(/\b(?:negative|positive)\b/g, "").trim();
    element.className = `${base} ${message ? tone === "success" ? "positive" : "negative" : ""}`.trim();
    moveTo(element, { focus, scroll });
    return true;
  }
  const fail = (e, options = {}) => {
    const message = e?.message || String(e || "发生未知错误");
    if (options.target && showFeedback(options.target, message, options)) return;
    if ($("center-error")) $("center-error").textContent = message;
  };
  async function history() {
    const own = ++sequence;
    $("center-error").textContent = "";
    if (submittedTaskTimer && typeof clearTimeout === "function") clearTimeout(submittedTaskTimer);
    $("center-list").textContent = "正在读取…";
    $("center-prev").disabled = true;
    $("center-next").disabled = true;
    const q = new URLSearchParams({ page: String(page), page_size: "20" });
    for (const k of ["kind", "status"])
      if ($("center-" + k).value) q.set(k, $("center-" + k).value);
    if (submittedTaskId) q.set("submitted", submittedTaskId);
    historyState(q);
    try {
      const p = await get("/api/v1/run-center?" + q);
      if (own !== sequence) return;
      total = p.total;
      $("center-list").innerHTML = table(p.items, true);
      $("center-notice").className = "muted";
      $("center-notice").textContent = p.notice || "";
      $("center-page").textContent = `第 ${page} 页 · ${total} 条`;
      $("center-prev").disabled = page <= 1;
      $("center-next").disabled = page * 20 >= total;
      if (submittedTaskId) await loadSubmittedTask(submittedTaskId, own);
    } catch (e) {
      if (own === sequence) {
        $("center-list").textContent = "读取失败，请重新筛选或刷新。";
        $("center-notice").className = "history-notice-error";
        $("center-notice").textContent = "历史记录读取失败：" + (e?.message || String(e));
      }
    }
  }
  function renderSubmittedTask(task) {
    const status = task?.status || "unknown";
    const detail = new URLSearchParams({ source: "task", record: task?.task_id || submittedTaskId });
    const complete = ["succeeded", "partial", "failed", "cancelled"].includes(status);
    const hasProgress = task?.progress !== null && task?.progress !== undefined && Number.isFinite(Number(task.progress));
    const progress = hasProgress ? Math.min(100, Math.max(0, Number(task.progress))) : null;
    const message = status === "failed"
      ? task.error || "任务失败，请打开详情查看原因。"
      : ["succeeded", "partial"].includes(status)
        ? "回测已完成，可以查看详情。"
        : status === "queued" ? "任务已排队，等待后台开始执行。"
          : status === "running" ? "任务正在执行；页面关闭后仍可从历史记录查看。"
            : "任务状态暂未记录，请刷新后查看。";
    return `<article class="submitted-task ${esc(status)}" tabindex="-1"><p class="preflight-kicker">刚提交的日线信号策略</p><h3>${esc(labels[status] || enumName(status))}</h3><p>任务 ID：<code>${esc(task?.task_id || submittedTaskId)}</code></p><p>${esc(status === "cancelled" ? "等待中的任务已取消，没有运行回测。" : message)}</p><p>进度：${progress === null ? "未记录" : `${progress}%`}${task?.message ? ` · ${esc(task.message)}` : ""}</p>${progress === null ? "" : `<div class="submitted-task-progress" role="progressbar" aria-label="任务进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${progress}"><span style="width:${progress}%"></span></div>`}<div class="submitted-task-actions"><button type="button" data-refresh-daily-task>刷新任务状态</button>${status === "queued" ? '<button type="button" data-cancel-daily-task>取消等待中的任务</button>' : ""}${complete ? `<a href="/backtests/detail?${esc(detail.toString())}">查看详情</a>` : ""}</div></article>`;
  }
  async function loadSubmittedTask(taskId, own = sequence) {
    if (!taskId || !$(`center-submitted-task`)) return;
    try {
      const task = await get(`/api/v1/daily-signal-strategies/${encodeURIComponent(taskId)}`);
      if (own !== sequence || submittedTaskId !== taskId) return;
      $("center-submitted-task").innerHTML = renderSubmittedTask(task);
      const done = ["succeeded", "partial", "failed", "cancelled"].includes(task.status);
      if (!done && submittedTaskPolls < 60 && typeof setTimeout === "function") {
        submittedTaskPolls++;
        submittedTaskTimer = setTimeout(() => loadSubmittedTask(taskId, own), 2000);
      } else if (!done && submittedTaskPolls >= 60) {
        $("center-submitted-task").insertAdjacentHTML("beforeend", '<p class="page-notice">已停止自动刷新以避免无上限轮询；任务仍在后台运行，请稍后点击“筛选 / 刷新”。</p>');
      }
    } catch (error) {
      if (own === sequence && submittedTaskId === taskId)
        $("center-submitted-task").innerHTML = `<article class="submitted-task failed"><p class="negative">任务状态暂时无法读取：${esc(error.message)}</p><button type="button" data-refresh-daily-task>重新读取任务</button></article>`;
    }
  }
  function historyState(q) {
    window.history.replaceState(null, "", location.pathname + "?" + q);
  }
  async function detail(query) {
    const own = ++sequence;
    if ($("zt-replay")) {
      $("zt-replay").querySelectorAll?.(".workbench-time-chart").forEach(host => window.WorkbenchCharts.clear(host));
      $("zt-replay").hidden = true;
    }
    $("center-result")?.querySelectorAll?.(".workbench-time-chart").forEach(host => window.WorkbenchCharts.clear(host));
    let row;
    try {
      row = await get("/api/v1/run-center/record?" + query);
    } catch (e) {
      if (own === sequence) fail(e, { target: "center-result", focus: true, scroll: false });
      return;
    }
    if (own !== sequence) return;
    $("center-result").className = "";
    $("center-title").textContent = row.label + " · 运行详情";
    $("center-identity").innerHTML =
      `<dl class="center-meta"><div><dt>运行身份</dt><dd>${esc(row.run_id || row.record_id)}</dd></div><div><dt>冻结范围</dt><dd>${scope(row)}</dd></div><div><dt>研究区间</dt><dd>${esc(known(row.start_date))} → ${esc(known(row.end_date))}</dd></div><div><dt>状态</dt><dd>${esc(labels[row.status] || row.status)}</dd></div><div><dt>${row.started_at ? "运行开始" : "记录创建"}</dt><dd>${esc(known(row.started_at || row.created_at))}</dd></div><div><dt>运行完成</dt><dd>${esc(known(row.completed_at))}</dd></div></dl>`;
    $("center-meaning").textContent = row.kind.includes("event")
      ? "事件样本与窗口收益，不代表资金组合回测。"
      : row.kind === "screen"
        ? "条件选股快照，不代表资金组合回测。"
        : "以下为原运行结果；组合指标不是单股表现。";
    $("center-detail-actions").innerHTML =
      `<a href="${esc(row.copy_url)}">复制参数</a>${row.report_url ? `<a href="${esc(row.report_url)}">原完整报告与图表</a>` : ""}${row.kind === "screen" && row.run_id ? `<a href="/api/v1/screens/runs/${encodeURIComponent(row.run_id)}/results.csv">下载筛选明细 CSV</a>` : ""}`;
    $("center-result").innerHTML =
      (row.error ? `<p class="negative">${esc(row.error)}</p>` : "") +
      (row.payload_unavailable
        ? "<p>记录超过有界读取上限，请通过原结果访问。</p>"
        : "") +
      resultSections(row.result);
    $("center-parameters").innerHTML =
      `${row.kind === "daily_signal" ? `<article class="strategy-summary"><h3>原运行策略中文摘要</h3><p>${esc(dailySignalSummary(row.spec))}</p></article>` : ""}<details><summary>原运行参数（中文展示，内部代码保留）</summary>${renderValue(row.spec)}</details>`;
    if (row.kind === "factor_lab")
      $("center-result").insertAdjacentHTML(
        "beforeend",
        `<p class="page-notice">${esc(catalog.ic_explanation || "IC / Rank IC 沿用原因子有效性口径；验证集选定策略，样本外不参与选择。")}</p>`,
      );
    if (!Object.keys(row.result).length && !row.error)
      $("center-result").textContent =
        "暂无已保存结果；运行中的任务可手动刷新本页。";
    $("center-raw").textContent = JSON.stringify(
      { spec: row.spec, result: row.result },
      null,
      2,
    );
    await originalDetails(row, own);
  }

  // Use the saved series only. A long run may be sampled, so never infer daily
  // returns or drawdown from two neighbouring display points.
  function renderReplay(data, daily) {
    const rows = data.series;
    if (!rows?.length || !$("zt-replay")) return;
    const root = $("zt-replay");
    root.hidden = false;
    const metrics = data.metrics || {};
    const fields = [
      ["total_return", "累计收益"], ["benchmark_total_return", "基准收益"],
      ["excess_return", "超额收益"], ["annualized_return", "年化收益"],
      ["max_drawdown", "最大回撤幅度"], ["sharpe_ratio", "夏普比率"]
    ];
    const stats = fields.map(([key,label], i) => {
      const n = finite(metrics[key]);
      const sign = i < 4 && n > 0;
      const style = sign ? "rise" : i < 4 && n < 0 ? "fall" : "";
      const value = n === null ? "未记录" : i === 5 ? n.toFixed(2)
        : (sign ? "+" : "") + percent(i === 4 ? Math.abs(n) : n);
      return `<div><span>${label}</span><b class="${style}">${value}</b></div>`;
    }).join("");
    const navId = daily ? "center-nav-chart" : "factor-nav-chart";
    const hasDrawdown = rows.some(r=>finite(r.drawdown) !== null);
    root.innerHTML = `<div class="zt-metrics zt-box">${stats}</div>
      <div class="zt-replay-grid">
        <div class="zt-box zt-curve">
          <div class="zt-row"><h2>净值走势</h2>${termHelp("nav", "")}<span>策略净值</span><span>基准净值</span></div>
          <div id="${navId}" class="workbench-time-chart"></div>
          <div id="zt-dd" class="workbench-time-chart" ${hasDrawdown ? "" : "hidden"}></div>
          <label class="zt-slider">选择日期<input id="center-chart-position" type="range" min="0" max="${rows.length-1}" aria-label="选择净值图交易日"></label>
        </div>
        <div class="zt-box zt-review">
          <div class="zt-row"><h2>当日复盘</h2><button aria-label="上一个记录日">‹</button><button aria-label="下一个记录日">›</button></div>
          <div id="center-nav-day" aria-live="polite"></div>
        </div>
      </div>
      <small>净值初始值为 1。图表最多抽取 2,000 个日期，成交仅匹配最近 2,000 条返回记录。完整数据见原报告与 CSV。</small>`;
    wireTermHelp(root);
    const slider = $("center-chart-position");
    const [previous,next] = root.querySelectorAll(".zt-review button");
    const fills = (daily ? data.orders : data.trades)?.filter(r=>r.status==="executed") || [];
    const dates = new Map(rows.map((row,i)=>[row.date,i]));
    function selectDay(day) {
      const index = dates.get(day);
      if (index === undefined) return;
      slider.value = index;
      slider.setAttribute("aria-valuetext",day);
      previous.disabled = index === 0;
      next.disabled = index === rows.length-1;
      const row = rows[index];
      const trades = fills.filter(r=>(daily ? r.execution_date : r.date)===day);
      const value = n => finite(n)?.toFixed(4) ?? "未记录";
      $("center-nav-day").innerHTML = `<strong>${esc(day)}</strong>
        <dl>${[["策略净值",value(row.portfolio_nav)],["基准净值",value(row.benchmark_nav)],
          ["净值差",finite(row.portfolio_nav) != null && finite(row.benchmark_nav) != null ? value(row.portfolio_nav-row.benchmark_nav) : "未记录"],
          ["当前回撤",percent(row.drawdown)],["账户总资产",amount(row.portfolio_value)],
          ["现金",amount(row.cash)],["持仓市值",amount(daily ? row.position_value : row.market_value)],
          ["累计交易成本",amount(daily ? row.total_cost : row.cumulative_cost)]]
          .map(([name,v])=>`<div><dt>${name}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl>
          <h3>当日成交</h3>${trades.map(r=>`<p>${esc(enumName(r.side))}　${esc(known(r.symbol))}<br>
          ${esc(known(r.shares))} 股 × ${esc(amount(daily ? r.execution_price : r.price))}</p>`).join("") || "<small>返回的记录中没有当日成交</small>"}`;
    }
    const nav = window.WorkbenchCharts.drawNav($(navId), rows, false, day => {
      selectDay(day);
      dd?.select(day);
    });
    const dd = hasDrawdown ? window.WorkbenchCharts.draw($("zt-dd"),rows,"date",
      [{key:"drawdown",label:"回撤",color:"#10a989",format:percent}],
      {title:"回撤走势",axisFormatter:percent,onSelect:day=>{selectDay(day);nav?.select(day);}}) : null;
    nav?.syncWith?.(dd);
    function move(i) {
      const day = rows[i]?.date;
      if (!day) return;
      selectDay(day);
      nav?.select(day);
      dd?.select(day);
    }
    previous.onclick = () => move(+slider.value-1);
    next.onclick = () => move(+slider.value+1);
    slider.oninput = () => move(+slider.value);
    move(rows.length-1);
  }

  async function originalDetails(row, own) {
    if (
      !row.run_id ||
      !["factor_backtest", "factor_lab", "daily_signal", "screen"].includes(row.kind) ||
      row.status !== "succeeded"
    )
      return;
    const endpoint =
      row.kind === "factor_backtest"
        ? "backtest-runs"
        : row.kind === "factor_lab"
          ? "factor-lab-runs"
          : row.kind === "daily_signal"
            ? "daily-signal-runs"
            : "screens/runs";
    try {
      const data = await get(
        "/api/v1/" + endpoint + "/" + encodeURIComponent(row.run_id),
      );
      if (own !== sequence) return;
      const names = {
        metrics: "回测指标",
        ic_summary: "因子有效性",
        factor_horizons: "Alphalens 多周期因子分析（下一交易日开盘起算；未扣成本）",
        monthly_returns: "月度收益（最近120个月）",
        strategies: "参数实验",
        validation: "分段表现",
        trades: "交易明细",
        positions: "持仓明细",
        selections: "因子选择",
        items: "选股结果",
        summary: "结果摘要",
        diagnostics: "诊断与限制",
        segments: "分段收益",
        yearly: "年度表现",
        group_returns: "分组收益",
        walk_forward: "滚动检验",
        coverage: "因子数据覆盖",
        signals: "信号明细",
        orders: "订单与成交",
        candidates: "候选选择",
        series: row.kind === "factor_backtest" ? "逐日净值记录" : "因子有效性时间序列",
      };
      const fragment = Object.entries(names)
        .filter(([k]) => data[k] != null && !(row.kind === "daily_signal" && ["signals", "orders", "positions", "series"].includes(k)))
        .map(
          ([k, label]) =>
            (k === "metrics" || k === "ic_summary" || k === "validation"
              ? "<details open><summary>"
              : "<details><summary>") +
            label +
            "</summary>" +
            renderValue(data[k]) +
            "</details>",
        )
        .join("");
      $("center-result").insertAdjacentHTML("beforeend", fragment);
      if (row.kind === "daily_signal") {
        const timeline = dailySignalTimeline(data.signals || [], data.orders || []);
        displayNames = data.display_metadata?.symbol_names || {};
        displayNameSource = data.display_metadata?.name_source || "historical_unrecorded";
        const view = dailyResultView(data, row.spec || data.spec || {});
        const reasons = [...new Set((data.orders || []).map((item) => item.reason).filter(Boolean))].sort();
        const symbols = [...new Set(timeline.map((item) => item.order?.symbol || item.signal?.symbol).filter(Boolean))].sort();
        const chartSymbols = [...new Set((data.spec?.symbols || row.spec?.symbols || symbols).map(String))].sort();
        const custom = `<section class="daily-result-layout">${renderTrustSummary(data.trust_summary)}${renderAccountOverview(view)}${renderAuditSummary(data.diagnostics?.account_audit || {}, data.account_audit || [])}${renderReproducibility(data.reproducibility || {})}<section class="price-signal-panel"><div class="price-controls"><h3>价格与信号</h3><label>选择股票<select id="center-price-symbol">${chartSymbols.map((value) => `<option value="${esc(value)}">${esc(stockLabel(value))}</option>`).join("")}</select></label><label>查看区间<select id="center-price-window"><option value="year">近一年</option><option value="all" selected>全部区间</option></select></label><label>图中事件<select id="center-price-events"><option value="all">全部事件</option><option value="signals">只看信号</option><option value="executed">只看成交</option></select></label></div><div id="center-price-chart" role="group" tabindex="0" aria-label="价格与信号图。点击图中日期或用左右方向键切换。">${chartSymbols.length ? "正在读取有界价格指标数据…" : "该历史运行没有可选的冻结股票记录。"}</div><div id="center-technical-chart" class="workbench-time-chart"></div><div id="center-price-navigation" class="price-day-navigation" hidden><button id="center-price-prev" type="button">上一交易日</button><label>跳转到日期 <input id="center-price-date" type="date" aria-label="跳转到价格图日期"></label><button id="center-price-next" type="button">下一交易日</button><span id="center-price-date-status" role="status"></span></div><label class="nav-slider-label" id="center-price-slider-label" hidden>选择日期 <input id="center-price-position" type="range" min="0" max="0" value="0" step="1" aria-label="选择价格信号图日期"></label><section id="center-price-detail" class="price-day-detail" tabindex="-1" aria-label="当天完整详情" hidden></section></section><section class="daily-executions"><h3>实际成交明细 ${termHelp("execution")}</h3><p class="muted">${displayNameSource === "current_catalog_not_historical" ? "历史运行未保存名称：中文名来自当前证券目录，可能不是运行时名称。" : displayNameSource === "historical_unrecorded" ? "历史运行没有可靠的中文名记录；显示代码，不推断运行时名称。" : "股票名称为运行时保存的目录快照；名称缺失时显示代码。"} 点击表头可排序或打开筛选。只显示实际成交，筛选覆盖本次运行的完整订单文件。</p><div id="center-execution-filter-panel" class="execution-filter-panel" hidden><form id="center-execution-filters"><p>筛选整个运行的已成交记录。可以同时选择多个条件。</p><label>搜索股票名称或代码<input id="center-execution-search" type="search" placeholder="输入股票名称或代码"></label><label>股票（可多选）<select id="center-execution-symbol" multiple size="5" aria-label="筛选多个股票">${chartSymbols.map((value) => `<option value="${esc(value)}">${esc(stockLabel(value))}</option>`).join("")}</select></label><label>买入或卖出<select id="center-execution-side"><option value="">全部</option><option value="buy">买入</option><option value="sell">卖出</option></select></label><label>成交日期从<input id="center-execution-from" type="date"></label><label>至<input id="center-execution-to" type="date"></label><label>成交金额至少（元）<input id="center-execution-min" type="number" step="any" min="0"></label><label>最多（元）<input id="center-execution-max" type="number" step="any" min="0"></label><div class="execution-filter-actions"><button type="submit">应用筛选</button><button type="button" id="center-execution-reset">清除筛选</button><button type="button" id="center-execution-close">关闭</button></div></form></div><div id="center-execution-list">${renderExecutedTrades([], { total: 0, download: `/api/v1/daily-signal-runs/${encodeURIComponent(row.run_id)}/downloads/orders.csv` })}</div></section><section class="daily-final-positions"><h3>回测结束日持仓</h3>${renderFinalPositions(view.finalPositions)}</section><section class="daily-unfilled"><h3>未成交与等待退出 ${termHelp("unfilled")} ${termHelp("t_plus_one")}</h3>${renderUnfilledOrders(view.unfilled)}</section><section class="daily-timeline"><h3>信号 → 指令 → 成交或未成交</h3><form id="center-timeline-filters" class="center-filters"><label>股票<select id="center-timeline-symbol"><option value="">全部</option>${symbols.map((value) => `<option value="${esc(value)}">${esc(stockLabel(value))}</option>`).join("")}</select></label><label>动作<select id="center-timeline-side"><option value="">全部</option><option value="buy">买入</option><option value="sell">卖出</option></select></label><label>结果<select id="center-timeline-status"><option value="">全部</option><option value="executed">已成交</option><option value="unfilled">未成交/失效</option><option value="retry">等待重试</option></select></label><label>实际成交日<input id="center-timeline-date" type="date"></label><label>未成交原因<select id="center-timeline-reason"><option value="">全部</option>${reasons.map((value) => `<option value="${esc(value)}">${esc(enumName(value))}</option>`).join("")}</select></label></form><div id="center-timeline-list">${renderDailyTimeline(timeline)}</div></section><details class="daily-account-table"><summary>每日账户变化</summary>${renderDailyAccounts(view.series)}</details><details><summary>每日账户核对（有界预览）</summary>${renderValue(data.account_audit || [])}</details><details><summary>原始信号、候选和完整诊断</summary>${renderValue({ signals: data.signals, candidates: data.candidates, diagnostics: data.diagnostics, reproducibility: data.reproducibility })}</details></section>`;
        $("center-result").insertAdjacentHTML("afterbegin", custom);
        renderReplay(data, true);
        let priceChart;
        let priceRequest = 0;
        let priceDayRequest = 0;
        let pricePayload = null;
        let priceDay = null;
        let priceDates = [];
        const priceDayCache = new Map();
        const priceDetail = $("center-price-detail");
        const closePriceDetail = (restoreFocus = true) => {
          priceDetail.hidden = true;
          if (restoreFocus) $("center-price-chart")?.focus?.({ preventScroll: true });
        };
        activePriceDismiss = {
          click(event) {
            if (own !== sequence || priceDetail.hidden || priceDetail.contains?.(event.target)) return;
            // The preview's button opens this panel during the same bubbling click.
            if (event.target.closest?.("[data-price-open-day]")) return;
            closePriceDetail(false);
          },
          keydown(event) {
            if (own !== sequence || priceDetail.hidden || event.key !== "Escape") return;
            closePriceDetail(priceDetail.contains?.(document.activeElement) === true);
          },
        };
        if (!priceDismissBound && typeof document.addEventListener === "function") {
          document.addEventListener("click", (event) => activePriceDismiss?.click(event));
          document.addEventListener("keydown", (event) => activePriceDismiss?.keydown(event));
          priceDismissBound = true;
        }
        const setPriceDay = (day) => {
          priceDay = day;
          const peek = $("center-price-peek");
          if (peek) peek.innerHTML = renderPriceDayPreview(day);
          if (!priceDetail.hidden) priceDetail.innerHTML = renderPriceDayDetail(day);
        };
        const redrawPriceChart = () => {
          if (!pricePayload) return;
          const host = $("center-price-plot");
          const model = priceChartData(pricePayload, $("center-price-events").value);
          priceChart = window.WorkbenchCharts.draw(host, model.rows, "date", model.lines, {
            title: "价格与移动平均线", markers: model.markers, skipUnsampled: true,
            onSelect: day => selectPriceIndex(priceDates.indexOf(day)),
          });
          window.WorkbenchCharts.drawIndicators?.($("center-technical-chart"), model.rows, day => selectPriceIndex(priceDates.indexOf(day)));
          const selected = priceDates[Number($("center-price-position").value)];
          if (selected) priceChart?.select(selected);

        };
        const selectPriceIndex = async (index) => {
          if (!pricePayload || !priceDates.length) return;
          const selected = Math.min(priceDates.length - 1, Math.max(0, Number(index) || 0));
          const day = priceDates[selected];
          $("center-price-position").value = String(selected);
          $("center-price-position").setAttribute?.("aria-valuetext", day);
          $("center-price-date").value = day;
          $("center-price-chart").setAttribute?.("aria-label", `价格与信号图，已选中 ${day}；左右方向键切换实际交易日。`);
          $("center-price-date-status").textContent = `已选中 ${day}。`;
          $("center-price-prev").disabled = selected === 0;
          $("center-price-next").disabled = selected === priceDates.length - 1;
          priceDay = null;
          priceChart?.select(day);
          $("center-price-peek").textContent = day + " · 正在读取当天已保存的记录…";
          if (!priceDetail.hidden) priceDetail.innerHTML = '<button type="button" data-price-close-day>关闭</button><p>正在读取当天已保存的记录…</p>';
          const request = ++priceDayRequest;
          const symbol = $("center-price-symbol").value;
          if (priceDayCache.has(day)) {
            setPriceDay(priceDayCache.get(day));
            return;
          }
          try {
            const result = await get(`/api/v1/daily-signal-runs/${encodeURIComponent(row.run_id)}/price-signals/day?symbol=${encodeURIComponent(symbol)}&date=${encodeURIComponent(day)}`);
            if (own !== sequence || request !== priceDayRequest || $("center-price-symbol")?.value !== symbol || priceDates[Number($("center-price-position").value)] !== day) return;
            priceDayCache.set(day, result);
            if (priceDayCache.size > 24) priceDayCache.delete(priceDayCache.keys().next().value);
            setPriceDay(result);
          } catch (error) {
            if (own !== sequence || request !== priceDayRequest) return;
            const message = `当天详情暂时无法读取：${esc(error.message)}。可重选日期重试。`;
            const peek = $("center-price-peek");
            if (peek) peek.innerHTML = `<strong>${esc(day)}</strong><p class="negative">${message}</p>`;
            if (!priceDetail.hidden) priceDetail.innerHTML = `<button type="button" data-price-close-day>关闭</button><p class="negative">${message}</p>`;
          }
        };
        const loadPriceChart = async () => {
          const symbol = $("center-price-symbol")?.value;
          if (!symbol) return;
          const request = ++priceRequest;
          ++priceDayRequest;
          pricePayload = null;
          priceDay = null;
          priceDates = [];
          const oldPlot = $("center-price-plot");
          if (oldPlot) window.WorkbenchCharts.clear(oldPlot);
          priceChart = null;
          priceDayCache.clear();
          priceDetail.hidden = true;
          $("center-price-chart").textContent = "正在读取该股票的有界价格指标与事件…";
          $("center-price-slider-label").hidden = true;
          $("center-price-navigation").hidden = true;
          try {
            const payload = await get(`/api/v1/daily-signal-runs/${encodeURIComponent(row.run_id)}/price-signals?symbol=${encodeURIComponent(symbol)}&limit=1200&window=${encodeURIComponent($("center-price-window").value)}`);
            if (own !== sequence || request !== priceRequest || $("center-price-symbol")?.value !== symbol) return;
            pricePayload = payload;
            priceDates = (Array.isArray(payload.date_index) && payload.date_index.length ? payload.date_index : (payload.series || []).map((item) => item.date)).map((value) => String(value).slice(0, 10));
            $("center-price-position").max = String(Math.max(0, priceDates.length - 1));
            $("center-price-slider-label").hidden = priceDates.length < 2;
            $("center-price-navigation").hidden = !priceDates.length;
            $("center-price-date").min = priceDates[0] || "";
            $("center-price-date").max = priceDates[priceDates.length - 1] || "";
            $("center-price-chart").innerHTML = `<h3>${esc(payload.symbol)} · 价格、MA 与信号</h3><p>价格与均线口径：${esc(enumName(payload.price_adjustment, "adjustment"))}。点击交易日可查看已保存的信号与执行记录。</p><div id="center-price-plot" class="workbench-time-chart"></div><div id="center-price-peek" aria-live="polite"></div>`;
            redrawPriceChart();
            const eventDates = [...(payload.signals || []).map((item) => item.signal_date), ...(payload.orders || []).flatMap((item) => [item.planned_execution_date, item.execution_date])]
              .map((value) => String(value || "").slice(0, 10)).filter((value) => priceDates.includes(value));
            const latestEvent = eventDates.sort().at(-1);
            await selectPriceIndex(latestEvent ? priceDates.indexOf(latestEvent) : priceDates.length - 1);
          } catch (error) {
            if (own === sequence && request === priceRequest) $("center-price-chart").innerHTML = `<p class="empty-state">${esc(error.message)}。旧运行可能没有价格指标产物；不会从当前行情倒推。</p>`;
          }
        };
        $("center-price-symbol")?.addEventListener("change", loadPriceChart);
        $("center-price-window")?.addEventListener("change", loadPriceChart);
        $("center-price-events")?.addEventListener("change", redrawPriceChart);
        $("center-price-position")?.addEventListener("input", (event) => selectPriceIndex(event.target.value));
        $("center-price-prev")?.addEventListener("click", () => selectPriceIndex(Number($("center-price-position").value) - 1));
        $("center-price-next")?.addEventListener("click", () => selectPriceIndex(Number($("center-price-position").value) + 1));
        $("center-price-date")?.addEventListener("change", (event) => {
          const index = nearestPriceDateIndex(priceDates, event.target.value);
          if (index < 0) return;
          selectPriceIndex(index);
          if (priceDates[index] !== event.target.value) $("center-price-date-status").textContent = `该日期无记录，已定位到 ${priceDates[index]}。`;
        });
        $("center-price-chart")?.addEventListener("click", (event) => {
          if (event.target.closest?.("[data-price-open-day]")) {
            priceDetail.hidden = false;
            priceDetail.innerHTML = priceDay ? renderPriceDayDetail(priceDay) : '<button type="button" data-price-close-day>关闭</button><p>正在读取当天已保存的记录…</p>';
            priceDetail.focus?.({ preventScroll: true });
            return;
          }

        });
        $("center-price-chart")?.addEventListener("keydown", (event) => {
          if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
          event.preventDefault();
          selectPriceIndex(Number($("center-price-position").value) + (event.key === "ArrowRight" ? 1 : -1));
        });
        priceDetail.addEventListener("click", (event) => {
          if (event.target.closest?.("[data-price-close-day]")) closePriceDetail();
        });

        if (chartSymbols.length) loadPriceChart();
        const executionState = { page: 1, page_size: 50, sort: "execution_date", direction: "desc", total: 0, rows: [], filters: {} };
        let executionRequest = 0;
        const executionList = $("center-execution-list");
        const executionPanel = $("center-execution-filter-panel");
        const executionDownload = `/api/v1/daily-signal-runs/${encodeURIComponent(row.run_id)}/downloads/orders.csv`;
        const drawExecutions = (error = "") => {
          executionList.innerHTML = renderExecutedTrades(executionState.rows, { ...executionState, download: executionDownload, error });
          (executionList.querySelectorAll?.("[data-execution-filter]") || []).forEach((button) => button.setAttribute("aria-expanded", String(!executionPanel.hidden)));
        };
        const loadExecutions = async () => {
          const request = ++executionRequest;
          const params = new URLSearchParams({ page: String(executionState.page), page_size: String(executionState.page_size), sort: executionState.sort, direction: executionState.direction, ...executionState.filters });
          executionList.setAttribute?.("aria-busy", "true");
          executionList.querySelector?.("[role=status]")?.replaceChildren?.(document.createTextNode("正在筛选完整成交记录…"));
          try {
            const result = await get(`/api/v1/daily-signal-runs/${encodeURIComponent(row.run_id)}/executed-orders?${params}`);
            if (own !== sequence || request !== executionRequest) return;
            executionState.rows = result.rows || [];
            executionState.total = result.total;
            drawExecutions();
          } catch (error) {
            if (own !== sequence || request !== executionRequest) return;
            executionState.rows = [];
            drawExecutions(`读取成交记录失败：${String(error?.message || error)}。请重试或下载 CSV。`);
          } finally {
            if (own === sequence && request === executionRequest) executionList.removeAttribute?.("aria-busy");
          }
        };
        const closeExecutionPanel = () => {
          executionPanel.hidden = true;
          (executionList.querySelectorAll?.("[data-execution-filter]") || []).forEach((button) => button.setAttribute("aria-expanded", "false"));
        };
        executionList.addEventListener("click", (event) => {
          const sort = event.target.closest?.("[data-execution-sort]")?.dataset.executionSort;
          if (sort) {
            executionState.direction = executionState.sort === sort && executionState.direction === "asc" ? "desc" : "asc";
            executionState.sort = sort;
            executionState.page = 1;
            loadExecutions();
          }
          if (event.target.closest?.("[data-execution-filter]")) {
            executionPanel.hidden = !executionPanel.hidden;
            (executionList.querySelectorAll?.("[data-execution-filter]") || []).forEach((button) => button.setAttribute("aria-expanded", String(!executionPanel.hidden)));
            if (!executionPanel.hidden) $("center-execution-search").focus({ preventScroll: true });
          }
          const page = event.target.closest?.("[data-execution-page]")?.dataset.executionPage;
          if (page) {
            executionState.page += page === "next" ? 1 : -1;
            loadExecutions();
          }
        });
        $("center-execution-search").addEventListener("input", (event) => {
          const term = event.target.value.trim().toLowerCase();
          [...$("center-execution-symbol").options].forEach((option) => { option.hidden = !!term && !option.textContent.toLowerCase().includes(term); });
        });
        $("center-execution-filters").addEventListener("submit", (event) => {
          event.preventDefault();
          const from = $("center-execution-from").value, to = $("center-execution-to").value;
          const min = $("center-execution-min").value, max = $("center-execution-max").value;
          if ((from && to && from > to) || (min !== "" && max !== "" && Number(min) > Number(max))) {
            executionPanel.querySelector("p").textContent = "起始日期或最低金额不能晚于、高于结束日期或最高金额。";
            return;
          }
          const selectedSymbols = [...$("center-execution-symbol").selectedOptions].map((option) => option.value);
          const search = $("center-execution-search").value.trim().toLowerCase();
          const searchedSymbols = search && !selectedSymbols.length
            ? chartSymbols.filter((symbol) => stockLabel(symbol).toLowerCase().includes(search))
            : selectedSymbols;
          if (search && !searchedSymbols.length) {
            executionPanel.querySelector("p").textContent = "没有匹配的运行股票，请修改名称或代码后再筛选。";
            return;
          }
          executionState.filters = Object.fromEntries(Object.entries({
            symbols: searchedSymbols.join(","),
            side: $("center-execution-side").value,
            date_from: from, date_to: to, min_notional: min, max_notional: max,
          }).filter(([, value]) => value !== ""));
          executionState.page = 1;
          closeExecutionPanel();
          loadExecutions();
        });
        $("center-execution-reset").addEventListener("click", () => {
          $("center-execution-filters").reset();
          [...$("center-execution-symbol").options].forEach((option) => { option.hidden = false; option.selected = false; });
          executionState.filters = {};
          executionState.page = 1;
          closeExecutionPanel();
          loadExecutions();
        });
        $("center-execution-close").addEventListener("click", closeExecutionPanel);
        document.addEventListener("click", (event) => {
          if (own !== sequence || executionPanel.hidden || executionPanel.contains?.(event.target) || event.target.closest?.("[data-execution-filter]")) return;
          closeExecutionPanel();
        });
        document.addEventListener("keydown", (event) => {
          if (own === sequence && event.key === "Escape" && !executionPanel.hidden) closeExecutionPanel();
        });
        loadExecutions();
        const updateTimeline = () => {
          $("center-timeline-list").innerHTML = renderDailyTimeline(timeline, {
            symbol: $("center-timeline-symbol").value,
            side: $("center-timeline-side").value,
            status: $("center-timeline-status").value,
            reason: $("center-timeline-reason").value,
            execution_date: $("center-timeline-date").value,
          });
        };
        $("center-timeline-filters").addEventListener("change", updateTimeline);
        wireTermHelp($("center-result"));
      }
      if (row.kind === "factor_lab" && data.series?.length) {
        const groups = new Map();
        for (const point of data.series) {
          if (!groups.has(point.factor)) groups.set(point.factor, []);
          groups.get(point.factor).push(point);
        }
        let chartIndex = 0;
        for (const [code, points] of groups) {
          const id = "center-ic-" + chartIndex++;
          $("center-result").insertAdjacentHTML("beforeend",
            `<article><h3>${esc(factorName(code))} · 因子有效性</h3><p>青绿色为 IC，棕色为 Rank IC。</p><div id="${id}" class="workbench-time-chart"></div><output id="${id}-sample"></output></article>`);
          const counts = new Map(points.map(row => [row.signal_date, row.sample_size]));
          const show = day => { $(id + "-sample").textContent = day + " · 样本 " + known(counts.get(day)); };
          const ic = window.WorkbenchCharts.draw($(id), points, "signal_date", [
            {key: "ic", label: "IC", color: "#24523b"}, {key: "rank_ic", label: "Rank IC", color: "#96742b"},
          ], {title: factorName(code) + " · IC 与 Rank IC", slider: true, onSelect: show});
          ic?.select(points[0].signal_date);
          show(points[0].signal_date);
        }
      }
      if (data.rolling_risk?.length) {
        $("center-result").insertAdjacentHTML("beforeend", '<article><h3>63个交易日滚动夏普</h3><p>新运行采用 quantstats-v1：无风险利率0，每年252个交易日，首日仅作净值基准；无波动或样本不足时不计算比率。</p><div id="center-risk-chart" class="workbench-time-chart"></div></article>');
        window.WorkbenchCharts.draw($("center-risk-chart"), data.rolling_risk, "date", [{key:"rolling_sharpe",label:"63日滚动夏普",color:"#24523b"}], {title:"63个交易日滚动夏普"});
      }
      if (row.kind === "factor_backtest" && data.series?.length) {
        renderReplay(data, false);
      }
    } catch (e) {
      if (own === sequence)
        $("center-result").insertAdjacentHTML(
          "beforeend",
          '<p class="page-notice">原结果文件暂不可用：' +
            esc(e.message) +
            "。上方保留数据库记录。</p>",
        );
    }
  }
  const readinessKinds = new Set(["factor_backtest", "factor_lab", "daily_signal", "screen"]);
  function setActiveDailyStep(targetId) {
    const nav = $("center-daily-progress");
    if (!nav || nav.hidden) return;
    for (const link of nav.querySelectorAll("a[href^='#']")) {
      if (link.getAttribute("href") === `#${targetId}`) link.setAttribute("aria-current", "step");
      else link.removeAttribute("aria-current");
    }
  }
  function wireDailyProgress() {
    const nav = $("center-daily-progress");
    if (!nav || nav.hidden) return;
    nav.addEventListener("click", (event) => {
      const link = event.target.closest?.("a[href^='#center-']");
      if (link) setActiveDailyStep(link.getAttribute("href").slice(1));
    });
    if (typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver((entries) => {
      const visible = entries.filter((entry) => entry.isIntersecting)
        .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
      if (visible.length) setActiveDailyStep(visible[0].target.id);
    }, { rootMargin: "-155px 0px -65% 0px", threshold: 0 });
    for (const link of nav.querySelectorAll("a[href^='#']")) {
      const section = $(link.getAttribute("href").slice(1));
      if (section) observer.observe(section);
    }
  }
  function jumpToCurrentIssue() {
    const form = $("center-copy-form");
    const invalidField = form?.querySelector?.('[aria-invalid="true"]');
    const issueSection = form?.querySelector?.(".field-errors")?.closest?.("fieldset, details");
    const blocked = checked && !(checked.report.ready === true || checked.report.status === "ready");
    const target = invalidField || (issueSection?.id === "center-daily-candidates" ? $("center-candidate-factor-add") : issueSection) || (blocked ? $("center-preflight-result") : $("center-daily-errors"));
    if (target?.tagName === "DETAILS") target.open = true;
    moveTo(target);
  }
  function setActionState() {
    if (!copy) return;
    const preflightButton = $("center-preflight");
    const submitButton = $("center-submit");
    let reason = "";
    let invalid = false;
    if (copy.kind === "daily_signal" && $("center-copy-form")) {
      try {
        const params = readParams($("center-copy-form"), copy.params);
        const size = params.stock_pool_id ? copy.scope?.length : params.symbols?.length;
        invalid = dailySignalIssues(params, size).length > 0;
      } catch (_) {
        invalid = true;
      }
    }
    if (busy) reason = "正在处理当前操作，请稍候。";
    else if (scopePending) reason = "正在读取所选股票池的冻结范围，请稍候。";
    else if (scopeError) reason = `股票范围读取失败：${scopeError}`;
    else if (invalid) reason = "请先修正页面中标出的配置问题。";
    else if (!checked) reason = "配置已就绪；请先检查本地数据。检查不会联网。";
    else if (!(checked.report.ready === true || checked.report.status === "ready")) reason = "本地数据检查仍有阻断，请按问题卡片处理后重新检查。";
    else reason = "本地数据检查通过，可以核对并运行。";
    if (preflightButton) {
      preflightButton.disabled = busy || scopePending || Boolean(scopeError) || invalid;
      preflightButton.title = preflightButton.disabled ? reason : "只检查本地数据，不联网、不下载、不运行";
    }
    if (submitButton) {
      submitButton.disabled = busy || invalid || !checked || !(checked.report.ready === true || checked.report.status === "ready");
      submitButton.title = submitButton.disabled ? reason : "先打开提交前核对，不会立即执行";
    }
    if ($("center-action-reason")) $("center-action-reason").textContent = reason;
    const state = busy || scopePending ? "loading" : scopeError || invalid ? "invalid" : !checked ? "unchecked" : submitButton?.disabled ? "blocked" : "ready";
    if ($("center-daily-actions")) $("center-daily-actions").className = `daily-action-bar state-${state}`;
    if ($("center-jump-issue")) {
      $("center-jump-issue").hidden = !(state === "invalid" || state === "blocked");
      $("center-jump-issue").textContent = state === "invalid" ? "定位配置问题" : "查看预检问题";
    }
  }
  function clearDailyIssues() {
    for (const id of ["center-scope-feedback", "center-candidate-feedback", "center-buy-feedback", "center-sell-feedback"])
      if ($(id)) $(id).innerHTML = "";
    for (const input of $("center-copy-form")?.querySelectorAll?.("[aria-invalid='true']") || []) {
      input.setAttribute?.("aria-invalid", "false");
      const message = $("error-" + input.id);
      if (message) message.textContent = "";
    }
    $("center-candidate-factor-add")?.removeAttribute?.("aria-invalid");
    $("center-candidate-factor-add")?.removeAttribute?.("aria-describedby");
  }
  function renderDailyIssues(issues) {
    clearDailyIssues();
    const groups = new Map();
    for (const issue of issues) {
      if (issue.code === "empty_candidate_factors") {
        $("center-candidate-factor-add")?.setAttribute?.("aria-invalid", "true");
        $("center-candidate-factor-add")?.setAttribute?.("aria-describedby", "center-candidate-feedback");
      }
      const feedback = {
        "center-scope-section": "center-scope-feedback",
        "center-daily-candidates": "center-candidate-feedback",
        "center-daily-buy": "center-buy-feedback",
        "center-daily-sell": "center-sell-feedback",
        "center-execution-details": "center-action-feedback",
      }[issue.target] || "center-action-feedback";
      if (!groups.has(feedback)) groups.set(feedback, []);
      groups.get(feedback).push(issue);
      if (issue.field) {
        const input = $("copy-" + issue.field);
        input?.setAttribute?.("aria-invalid", "true");
        input?.setAttribute?.("aria-describedby", "error-copy-" + issue.field);
        const message = $("error-copy-" + issue.field);
        if (message) message.textContent = issue.message;
      }
    }
    for (const [id, items] of groups) {
      const element = $(id);
      if (!element) continue;
      element.innerHTML = `<div class="field-errors"><ul>${items.map((issue) => `<li>${esc(issue.message)}${issue.fix ? ` <button type="button" data-quick-fix="${esc(issue.fix.field)}" data-value="${esc(issue.fix.value)}">${esc(issue.fix.label)}</button>` : ""}</li>`).join("")}</ul></div>`;
    }
  }
  function refreshDailyUX() {
    if (!copy || copy.kind !== "daily_signal" || !$(`center-daily-summary-text`)) return;
    try {
      const params = readParams($("center-copy-form"), copy.params);
      const scopeSize = scopePending ? undefined : params.stock_pool_id ? copy.scope?.length : params.symbols?.length;
      $("center-daily-summary-text").textContent = dailySignalSummary(params, scopeSize);
      const issues = dailySignalIssues(params, scopeSize);
      renderDailyIssues(issues);
      $("center-daily-errors").innerHTML = issues.length
        ? `<div class="field-errors"><strong>还有 ${issues.length} 个配置问题。问题已显示在对应设置旁边，可直接前往修改。</strong><ul>${issues.map((item) => `<li><button type="button" data-go-to="${esc(item.target)}">${esc(item.message)}</button></li>`).join("")}</ul></div>`
        : '<p class="positive">字段格式检查通过；仍需执行后端本地数据预检。</p>';
      const rows = $("center-copy-form").querySelectorAll(".signal-rule-row");
      for (const row of rows) {
        const number = (selector) => {
          const value = row.querySelector(selector).value;
          return value === "" ? null : Number(value);
        };
        row.querySelector(".rule-explanation").textContent = ruleText({
          kind: row.querySelector("[data-rule-kind]").value,
          operator: row.querySelector("[data-rule-operator]").value,
          window: number("[data-rule-window]"),
          short_window: number("[data-rule-short]"),
          long_window: number("[data-rule-long]"),
          threshold: number("[data-rule-threshold]"),
        });
      }
      setActionState();
    } catch (error) {
      $("center-daily-errors").textContent = "配置暂时无法读取：" + error.message;
    }
  }
  function invalidate() {
    let changeNotice = "参数有变化，请重新预检。";
    if (dataPlan?.input?.parameters && $("center-copy-form")) {
      try {
        const current = readParams($("center-copy-form"), copy?.params || {});
        if (current.stock_pool_id) delete current.symbols;
        const differences = parameterDifferences(current, dataPlan.input.parameters);
        const detail = differences.length
          ? differences.map((item) => `${item.label} ${known(item.previous)} → ${known(item.current)}`).join("；")
          : "规则或冻结范围已经变化";
        changeNotice = `${detail}。旧计划仍保留，但不能代替当前参数；请重新预检。`;
        setPlanUrl(null);
        freezeCheckedDates(current);
      } catch (_error) {
        setPlanUrl(null);
      }
    }
    checked = null;
    dataPlan = null;
    planSequence++;
    planPolls = 0;
    if (planTimer && typeof clearTimeout === "function") clearTimeout(planTimer);
    if ($("center-review")) $("center-review").hidden = true;
    if ($("center-action-feedback")) $("center-action-feedback").textContent = "";
    if ($("center-preflight-result"))
      $("center-preflight-result").textContent = changeNotice;
    if ($("center-data-plan")) $("center-data-plan").hidden = true;
    if ($("center-plan-status")) $("center-plan-status").textContent = "";
    refreshDailyUX();
    setActionState();
    if ($("center-copy-form")) wireTermHelp($("center-copy-form"));
  }
  async function configure(query, freshKind = null) {
    if (typeof query === "string") query = new URLSearchParams(query);
    const own = ++sequence;
    copy = null;
    checked = null;
    let data,
      restoredPlan = null;
    try {
      data = await get(
        freshKind
          ? "/api/v1/run-center/configuration?kind=" + freshKind
          : "/api/v1/run-center/copy?" + query,
      );
      if (freshKind && query.has("data_plan")) {
        restoredPlan = await get(
          `/api/v1/research-data/plans/${encodeURIComponent(query.get("data_plan"))}`,
        );
        data = restoreDataPlanConfiguration(data, restoredPlan, freshKind);
      }
    } catch (e) {
      if (own === sequence)
        fail(
          query.has("data_plan")
            ? Error("补齐计划恢复失败：" + e.message)
            : e,
          { target: "center-copy-warning", focus: true, scroll: false },
        );
      return;
    }
    if (own !== sequence) return;
    if (freshKind && !restoredPlan) {
      if (query.has("stock")) {
        if (!/^[0-9]{6}$/.test(query.get("stock")))
          throw Error("旧链接股票代码无效，请明确选择范围");
        data.params.symbols = [query.get("stock")];
        if (freshKind === "factor_backtest") data.params.top_n = 1;
        if (freshKind === "daily_signal") {
          data.params.candidate_count = 1;
          data.params.max_positions = 1;
        }
      }
      for (const key of ["start_date", "end_date", "factor", "adjustment"])
        if (query.has(key) && key in data.params)
          data.params[key] = query.get(key);
      if (query.has("benchmark"))
        data.params.benchmark_symbol = query.get("benchmark");
      if (query.has("screen_source")) {
        const run = await get(
          "/api/v1/screens/runs/" +
            encodeURIComponent(query.get("screen_source")),
        );
        if (own !== sequence) return;
        const symbols = (run.items || [])
          .filter((r) => r.selected)
          .map((r) => r.symbol);
        if (!symbols.length || symbols.length > 500)
          throw Error("来源选股没有可预填的冻结股票范围");
        data.params.symbols = symbols;
        data.scope = symbols;
        data.source_run_id = run.run_id;
        if (freshKind === "factor_backtest")
          data.params.top_n = Math.min(data.params.top_n, symbols.length);
        if (freshKind === "daily_signal") {
          data.params.candidate_count = Math.min(
            data.params.candidate_count,
            symbols.length,
          );
          data.params.max_positions = Math.min(
            data.params.max_positions,
            symbols.length,
          );
        }
      }
    }
    if (restoredPlan) {
      const ignored = ["stock", "start_date", "end_date", "factor", "adjustment", "benchmark", "screen_source"]
        .filter((key) => query.has(key));
      if (ignored.length)
        data.warnings.push(
          `已按补齐计划 ${restoredPlan.plan_id} 恢复冻结参数；URL 中的 ${ignored.join("、")} 未覆盖该计划。`,
        );
      freezeCheckedDates(data.params);
    }
    copy = data;
    scopeAdjustment = data.params.scope_adjustment || null;
    $("center-title").textContent =
      data.label + (freshKind ? " · 新建配置" : " · 复制配置");
    $("center-page-description").textContent = "先设置研究范围与条件，再检查本地数据。只有提交前再次确认后，才会创建回测任务。";
    $("center-configure-title").textContent =
      data.label + (freshKind ? " · 新建配置" : " · 复制配置");
    $("center-copy-source").textContent = data.source_run_id
      ? "参数来源：" + data.source_run_id + "；只预填，尚未执行。"
      : "新建配置：当前接口默认值，尚未执行。";
    $("center-copy-warning").textContent =
      data.warnings.join("；") ||
      "保留原运行参数及范围；执行前请核对。新运行使用当前本地数据，不保证重现旧结果。";
    const common = new Set([
      "symbol",
      "symbols",
      "stock_pool_id",
      "stock_pool_revision",
      "start_date",
      "end_date",
      "as_of",
      "factor",
      "top_n",
      "factors",
      "conditions",
      "windows",
      "source",
      "name",
      "factor_direction",
      "rebalance",
      "top_n_values",
      "rebalance_values",
      "quantiles",
      "candidate_factors",
      "candidate_count",
      "candidate_refresh",
      "buy_rules",
      "sell_rules",
      "buy_rule_mode",
      "sell_rule_mode",
      "exit_on_candidate_drop",
      "max_positions",
    ]);
    const range = new Set([
      "symbols",
      "symbol",
      "stock_pool_id",
      "stock_pool_revision",
      "start_date",
      "end_date",
      "as_of",
      "universe_mode",
      "benchmark_symbol",
      "adjustment",
      "source",
    ]);
    const costs = new Set([
      "initial_capital",
      "commission_bps",
      "commission_bps_values",
      "slippage_bps",
      "stamp_duty_bps",
      "lot_size",
      "round_trip_cost_bps",
    ]);
    for (const id of [
      "center-scope-fields",
      "center-common-fields",
      "center-candidate-fields",
      "center-buy-fields",
      "center-sell-fields",
      "center-advanced-fields",
      "center-cost-fields",
    ])
      $(id).innerHTML = "";
    for (const [key, value] of Object.entries(data.params)) {
      if (value === null || key === "scope_adjustment") continue;
      const html = field(key, value, data.schema.properties[key] || {});
      let destination = range.has(key)
        ? "center-scope-fields"
        : costs.has(key) || (data.kind === "daily_signal" && key === "max_positions")
          ? "center-cost-fields"
          : common.has(key)
            ? "center-common-fields"
            : "center-advanced-fields";
      if (data.kind === "daily_signal") {
        if (["candidate_factors", "candidate_count", "candidate_refresh"].includes(key)) destination = "center-candidate-fields";
        if (["buy_rules", "buy_rule_mode"].includes(key)) destination = "center-buy-fields";
        if (["sell_rules", "sell_rule_mode", "exit_on_candidate_drop"].includes(key)) destination = "center-sell-fields";
      }
      $(destination).insertAdjacentHTML("beforeend", html);
    }
    const isDaily = data.kind === "daily_signal";
    $("center-generic-method").hidden = isDaily;
    for (const id of ["center-daily-progress", "center-daily-mode", "center-daily-templates", "center-daily-candidates", "center-daily-buy", "center-daily-sell", "center-daily-summary"])
      $(id).hidden = !isDaily;
    if (isDaily) {
      wireDailyProgress();
      const assumptions = catalog.daily_signal_execution || {};
      $("center-execution-assumptions").innerHTML = Object.values(assumptions)
        .map((item) => `<li>${esc(item)}</li>`).join("");
      const setMode = (advanced) => {
        $("center-advanced-details").open = advanced;
        $("center-execution-details").open = advanced;
        $("center-mode-simple").setAttribute?.("aria-pressed", String(!advanced));
        $("center-mode-advanced").setAttribute?.("aria-pressed", String(advanced));
      };
      $("center-mode-simple").addEventListener("click", () => setMode(false));
      $("center-mode-advanced").addEventListener("click", () => setMode(true));
      setMode(false);
    }
    if (!freshKind && data.params.stock_pool_id) {
      for (const key of ["stock_pool_id", "stock_pool_revision"])
        if ($("copy-" + key)) $("copy-" + key).readOnly = true;
    }
    if ($("center-factor-add"))
      $("center-factor-add").addEventListener("click", () => {
        if (
          $("center-factor-rows").querySelectorAll(".factor-editor-row")
            .length >= 12
        ) {
          fail(Error("最多 12 个因子"), { target: "center-common-feedback", focus: true, scroll: false });
          return;
        }
        $("center-factor-rows").insertAdjacentHTML("beforeend", factorRow());
        invalidate();
      });
    if ($("center-candidate-factor-add"))
      $("center-candidate-factor-add").addEventListener("click", () => {
        if ($("center-candidate-factor-rows").querySelectorAll(".candidate-factor-row").length >= 12) return fail(Error("最多 12 个候选因子"), { target: "center-candidate-feedback", focus: true, scroll: false });
        $("center-candidate-factor-rows").insertAdjacentHTML("beforeend", candidateFactorRow());
        invalidate();
      });
    for (const button of $("center-copy-form").querySelectorAll("[data-rule-add]"))
      button.addEventListener("click", () => {
        const side = button.dataset.ruleAdd;
        $("center-" + side + "-rule-rows").insertAdjacentHTML("beforeend", signalRuleRow(undefined, side));
        invalidate();
      });
    for (const button of $("center-copy-form").querySelectorAll("[data-daily-template]"))
      button.addEventListener("click", () => {
        const template = dailyTemplates[button.dataset.dailyTemplate];
        if (!template || copy.kind !== "daily_signal") return;
        for (const side of ["buy", "sell"])
          $("center-" + side + "-rule-rows").innerHTML = template[side + "_rules"]
            .map((item) => signalRuleRow(item, side)).join("");
        $("copy-buy_rule_mode").value = template.buy_rule_mode;
        $("copy-sell_rule_mode").value = template.sell_rule_mode;
        invalidate();
        $("center-copy-warning").textContent = "已套用配置示例；冻结股票范围和 revision 未改变。模板不会预检、下载或执行。";
      });
    $("center-copy-form").addEventListener("click", (e) => {
      const quick = e.target.closest?.("[data-quick-fix]");
      if (quick) {
        const input = $("copy-" + quick.dataset.quickFix);
        if (input) {
          input.value = quick.dataset.value;
          invalidate();
          moveTo(input);
        }
        return;
      }
      const jump = e.target.closest?.("[data-go-to]");
      if (jump) {
        const target = jump.dataset.goTo === "center-daily-candidates" && $("center-candidate-factor-add")
          ? $("center-candidate-factor-add") : $(jump.dataset.goTo);
        if (target?.tagName === "DETAILS") target.open = true;
        moveTo(target);
        return;
      }
      const button = e.target.closest?.("[data-factor-remove],[data-candidate-remove],[data-rule-remove]");
      if (button) {
        button.closest(".factor-editor-row,.signal-rule-row").remove();
        invalidate();
      }
    });
    $("center-preflight-result").addEventListener("click", (event) => {
      const preflightRoot = $("center-preflight-result");
      if (event.target.closest?.("[data-clear-problem-filter]")) {
        const filter = preflightRoot.querySelector("[data-preflight-filter]");
        preflightRoot.querySelectorAll(".preflight-checks tbody tr").forEach((row) => { row.hidden = false; });
        const selected = filter?.dataset.symbol;
        filter.hidden = true;
        [...preflightRoot.querySelectorAll("[data-show-problem]")]
          .find((button) => button.dataset.showProblem === selected)?.focus?.({ preventScroll: true });
        return;
      }
      const symbolButton = event.target.closest?.("[data-show-problem],[data-exclude-problem]");
      if (symbolButton && checked?.report) {
        const symbol = symbolButton.dataset.showProblem || symbolButton.dataset.excludeProblem;
        const issues = (checked.report.checks || []).filter((item) => item.symbol === symbol && item.status !== "ready");
        if (!issues.length) return;
        if (symbolButton.dataset.showProblem) {
          const rows = [...preflightRoot.querySelectorAll(".preflight-checks tbody tr")];
          const matches = rows.filter((row) => row.dataset.checkSymbol === symbol && row.dataset.checkStatus !== "ready");
          rows.forEach((row) => {
            row.hidden = !matches.includes(row);
            if (!row.hidden) row.querySelector("details")?.setAttribute("open", "");
          });
          const filter = preflightRoot.querySelector("[data-preflight-filter]");
          if (filter) {
            filter.hidden = false;
            filter.dataset.symbol = symbol;
            filter.querySelector("[data-preflight-filter-label]").textContent = `只看 ${symbol}：显示 ${matches.length} 项检查（包含不同复权口径）；可点击“显示全部检查”恢复。`;
          }
          showFeedback("center-action-feedback", `${symbol}：${issues.map((item) => item.reason || "问题原因未记录").join("；")}。可以查看日期和证据，或主动排除并重新预检。`, { scroll: false });
          return;
        }
        try {
          const params = currentParams();
          const existing = scopeAdjustment?.excluded || [];
          const original = scopeAdjustment?.source_symbols || (params.stock_pool_id ? copy.scope : params.symbols);
          const next = (params.stock_pool_id ? copy.scope : params.symbols || []).filter((code) => code !== symbol);
          if (!next.length) throw Error("本次研究至少需要保留一只股票。");
          if (params.candidate_count > next.length || params.max_positions > next.length)
            throw Error(`排除 ${symbol} 后只剩 ${next.length} 只股票；请先将候选数量及最大持仓调整到范围以内，再重新选择排除。`);
          const reason = issues.map((item) => item.reason || "预检未通过").join("；").slice(0, 200);
          const notice = `从本次研究排除 ${symbol}？原因：${reason}。研究区间 ${params.start_date} 至 ${params.end_date}；新冻结范围 ${next.length} 只；候选 ${params.candidate_count} 只，最大持仓 ${params.max_positions} 只。此操作不修复 ${symbol} 的数据；将重新预检，原预检和处理计划不能解锁新范围。可以返回原股票池继续核验。`;
          if (!window.confirm(notice)) return;
          const adjustment = scopeAdjustment || {
            pool_id: params.stock_pool_id || null,
            pool_revision: params.stock_pool_id ? Number(params.stock_pool_revision) : null,
            source_symbols: params.stock_pool_id ? null : [...original],
            excluded: [],
          };
          adjustment.excluded.push({ symbol, reason });
          copy.params.stock_pool_id = null;
          copy.params.stock_pool_revision = null;
          copy.params.symbols = next;
          copy.scope = next;
          if ($("copy-stock_pool_id")) $("copy-stock_pool_id").value = "";
          if ($("copy-stock_pool_revision")) $("copy-stock_pool_revision").value = "";
          if ($("copy-symbols")) { $("copy-symbols").disabled = false; $("copy-symbols").value = next.join("\n"); }
          if ($("center-select-pool")) $("center-select-pool").value = "manual";
          if ($("center-pool-preview")) $("center-pool-preview").textContent = `本次明确排除：${adjustment.excluded.map((item) => item.symbol).join("、")}；原范围的数据问题仍未解决。选择原股票池可以恢复原范围。`;
          invalidate();
          scopeAdjustment = adjustment;
          refreshDailyUX();
          showFeedback("center-action-feedback", `已从本次研究排除 ${symbol}。请重新检查当前 ${next.length} 只股票；不会自动下载或提交。`, { scroll: false, tone: "success" });
        } catch (error) {
          fail(error, { target: "center-action-feedback", focus: true, scroll: false });
        }
        return;
      }
      const action = event.target.closest?.("[data-preflight-action]");
      if (!action) return;
      if (action.dataset.preflightAction === "update-field") {
        const input = $("copy-" + action.dataset.field);
        if (!input) return;
        input.value = action.dataset.value;
        invalidate();
        moveTo(input);
      } else if (action.dataset.preflightAction === "focus-field") {
        moveTo($("copy-" + action.dataset.field));
      } else if (action.dataset.preflightAction === "focus-section") {
        moveTo($(action.dataset.target));
      } else if (action.dataset.preflightAction === "show-plan") {
        moveTo($("center-data-plan"), { focus: false, scroll: true });
        if (dataPlan?.input?.parameters && paramsKey(dataPlan.input.parameters) === paramsKey(currentParams()))
          $("center-plan-status")?.focus?.({ preventScroll: true });
        else planAction("create");
      }
    });
    $("center-missing-confirm").parentElement.hidden =
      !data.missing_fields.length;
    $("center-preflight").hidden = !readinessKinds.has(data.kind);
    invalidate();
    wireTermHelp($("center-copy-form"));
    if (freshKind) await loadPools(own);
    if (restoredPlan && copy.kind === "daily_signal") {
      const planOwn = planSequence;
      try {
        const plan = restoredPlan;
        if (planOwn === planSequence) {
          planPolls = 0;
          showDataPlan(plan);
          if (plan.task?.status === "succeeded") await recheckCompletedPlan(plan, planOwn);
          else schedulePlanRefresh(planOwn);
        }
      } catch (error) {
        if (planOwn === planSequence) fail(Error("补齐计划恢复失败：" + error.message), { target: "center-action-feedback", focus: true, scroll: false });
      }
    }
  }
  async function loadPools(own) {
    if (copy?.params?.stock_pool_id) {
      scopePending = true;
      scopeError = null;
      refreshDailyUX();
    }
    try {
      const pools = await get("/api/v1/stock-pools?include_archived=false");
      if (own !== sequence) return;
      const items = Array.isArray(pools) ? pools : pools.items;
      const frozenValue = copy.params.stock_pool_id
        ? `${copy.params.stock_pool_id}:${copy.params.stock_pool_revision}`
        : null;
      const frozenListed = items.some(
        (item) => `${item.pool_id}:${item.current_revision}` === frozenValue,
      );
      $("center-pool-selector").innerHTML =
        `<label>范围来源<select id="center-select-pool"><option value="manual">手动股票代码（不冒充历史指数成分）</option>${frozenValue && !frozenListed ? `<option value="${esc(frozenValue)}">补齐计划冻结股票池 · r${esc(copy.params.stock_pool_revision)}</option>` : ""}${items.map((p) => `<option value="${esc(p.pool_id)}:${p.current_revision}">${esc(p.name)} · r${p.current_revision}</option>`).join("")}</select></label><p id="center-pool-preview"></p>`;
      if (!frozenValue && copy.scope?.length) {
        $("center-pool-preview").textContent =
          `已恢复计划明确范围 · ${copy.scope.length} 只：${copy.scope.join(" ")}`;
      }
      const selectPool = async (value, { changed = false } = {}) => {
        const generation = ++poolSequence;
        if (changed) { scopeAdjustment = null; invalidate(); }
        scopePending = true;
        scopeError = null;
        const manualInput = $("center-copy-form").querySelector?.('[data-param="symbols"]');
        if (manualInput) manualInput.disabled = value !== "manual";
        $("center-pool-preview").textContent = value === "manual"
          ? "使用明确输入的股票代码。"
          : "正在读取所选 revision 的冻结股票范围…";
        setActionState();
        try {
          if (value === "manual") {
            copy.params.stock_pool_id = null;
            copy.params.stock_pool_revision = null;
            copy.scope = [];
            return;
          }
          const split = value.lastIndexOf(":"),
            id = value.slice(0, split),
            revision = Number(value.slice(split + 1));
          const pool = await get(
            `/api/v1/stock-pools/${encodeURIComponent(id)}?revision=${revision}`,
          );
          if (generation !== poolSequence || own !== sequence) return;
          if (!pool.symbols?.length) throw Error("所选 revision 没有冻结股票");
          copy.params.stock_pool_id = id;
          copy.params.stock_pool_revision = revision;
          copy.scope = pool.symbols;
          if ($("copy-stock_pool_id")) $("copy-stock_pool_id").value = id;
          if ($("copy-stock_pool_revision")) $("copy-stock_pool_revision").value = String(revision);
          $("center-pool-preview").textContent =
            `冻结 ${id} · r${revision} · ${pool.symbols.length} 只：${pool.symbols.join(" ")}`;
        } catch (e) {
          if (generation === poolSequence) {
            scopeError = e.message;
            $("center-pool-preview").innerHTML = `<span class="negative">股票池读取失败：${esc(e.message)}</span> <button type="button" id="center-pool-retry">重试读取</button>`;
            $("center-pool-retry")?.addEventListener?.("click", () => selectPool(value));
          }
        } finally {
          if (generation === poolSequence) {
            scopePending = false;
            refreshDailyUX();
            setActionState();
          }
        }
      };
      if (frozenValue) {
        $("center-select-pool").value = frozenValue;
        await selectPool(frozenValue);
      }
      $("center-select-pool").addEventListener("change", async () => {
        await selectPool($("center-select-pool").value, { changed: true });
      });
    } catch (e) {
      if (own === sequence)
        $("center-pool-selector").textContent =
          "股票池列表暂不可用：" + e.message + "；可明确输入股票代码。";
      scopeError = e.message;
      setActionState();
    }
  }
  let poolSequence = 0,
    scopePending = false,
    scopeError = null;
  function currentParams() {
    if (scopePending || scopeError)
      throw Error(scopeError || "股票池读取中，请稍候");
    const params = readParams($("center-copy-form"), copy.params);
    if (scopeAdjustment) params.scope_adjustment = structuredClone(scopeAdjustment);
    else delete params.scope_adjustment;
    if (params.stock_pool_id) {
      delete params.symbols;
    } else if ("symbols" in params && !params.symbols?.length)
      throw Error("请明确输入冻结股票范围，不能使用隐式默认池");
    if (copy.kind === "daily_signal") {
      const errors = validateDailySignal(
        params,
        params.stock_pool_id ? copy.scope?.length : params.symbols?.length,
      );
      if (errors.length) throw Error(errors[0]);
    }
    return params;
  }
  const paramsKey = (value) => JSON.stringify(normalizedParameterIdentity(value));
  function setPlanUrl(planId) {
    const query = new URLSearchParams(location.search);
    if (planId) query.set("data_plan", planId);
    else query.delete("data_plan");
    window.history.replaceState(null, "", location.pathname + (query.size ? "?" + query : ""));
  }
  function freezeCheckedDates(params) {
    if (!params?.start_date || !params?.end_date) return;
    const query = new URLSearchParams(location.search);
    query.set("start_date", params.start_date);
    query.set("end_date", params.end_date);
    window.history.replaceState(null, "", location.pathname + "?" + query.toString());
  }
  function parameterDifferences(current = {}, frozen = {}) {
    const labels = { start_date: "开始日期", end_date: "结束日期", stock_pool_id: "股票池", stock_pool_revision: "股票池 revision", adjustment: "复权口径" };
    return Object.keys(labels)
      .filter((key) => JSON.stringify(current?.[key] ?? null) !== JSON.stringify(frozen?.[key] ?? null))
      .map((key) => ({ field: key, label: labels[key], previous: frozen?.[key] ?? "未记录", current: current?.[key] ?? "未记录" }));
  }
  function showDataPlan(plan) {
    const status = $("center-plan-status");
    const openSummaries = status?.querySelectorAll
      ? [...status.querySelectorAll("details[open] > summary")].map((item) => item.textContent)
      : [];
    dataPlan = plan;
    $("center-data-plan").hidden = false;
    status.innerHTML = renderDataPlan(plan);
    const snapshotIdentity = status.querySelector?.("[data-plan-snapshot-identity]");
    try {
      const current = currentParams();
      const differences = parameterDifferences(current, plan.input?.parameters || {});
      if (snapshotIdentity)
        snapshotIdentity.textContent = differences.length
          ? `与当前参数不同：${differences.map((item) => `${item.label} ${known(item.previous)} → ${known(item.current)}`).join("；")}。旧计划不能解锁当前参数。`
          : "与当前页面参数一致。";
      if (differences.length)
        status.insertAdjacentHTML(
          "afterbegin",
          `<p class="page-notice">这是另一个参数范围的计划：${esc(differences.map((item) => `${item.label} ${known(item.previous)} → ${known(item.current)}`).join("；"))}。计划本身仍保留，但当前参数必须重新预检。</p>`,
        );
    } catch (_error) {
      if (snapshotIdentity) snapshotIdentity.textContent = "当前页面参数暂时无法比较。";
    }
    const reportButton = status.querySelector?.("[data-plan-report-toggle]");
    if (reportButton) reportButton.addEventListener("click", () => {
      const target = status.querySelector("[data-plan-report-target]");
      const opening = target.hidden;
      target.hidden = !opening;
      if (opening && !target.innerHTML) target.innerHTML = renderPreflight(plan.report || {});
      reportButton.textContent = opening ? "收起完整历史快照" : "按需查看完整历史快照";
    });
    if (openSummaries.length && status.querySelectorAll)
      for (const summary of status.querySelectorAll("details > summary"))
        if (openSummaries.includes(summary.textContent)) summary.parentElement.open = true;
    if (plan.plan_id) {
      const returnTo = `/backtests/daily-signals?${new URLSearchParams({ data_plan: plan.plan_id })}`;
      const managed = plan.report?.affected_symbols?.[0] || plan.input?.resolved_symbols?.[0] || "";
      const dataQuery = new URLSearchParams({ research_data_plan: plan.plan_id, return_to: returnTo });
      if (managed) dataQuery.set("managed", managed);
      $("center-plan-status").insertAdjacentHTML("beforeend", `<p><a href="/data?${esc(dataQuery.toString())}#research-data-panel">前往数据与股票池处理问题</a> · 返回时恢复本计划的冻结参数，不会自动下载或运行回测。</p>`);
    }
    const taskStatus = plan.task?.status;
    $("center-plan-create").hidden = true;
    $("center-plan-confirm").hidden = !(plan.status === "draft" && plan.items?.length);
    $("center-plan-retry").hidden = taskStatus !== "failed" || dataPlanExecutionSummary(plan).retryable < 1;
    $("center-plan-verify-gaps").hidden = plan.gap_verification?.requires_confirmation !== true;
    $("center-plan-verify-gaps").textContent = (plan.gap_verification?.tasks || []).some((task) => task.status === "failed")
      ? "确认重试缺口核验"
      : "确认核验缺失日期";
    $("center-plan-refresh").hidden = !plan.plan_id;
    setPlanUrl(plan.plan_id);
  }
  async function recheckCompletedPlan(plan, own, source = "补齐任务") {
    const report = await get(`/api/v1/research-data/plans/${encodeURIComponent(plan.plan_id)}/preflight`, { method: "POST" });
    if (own !== planSequence || dataPlan?.plan_id !== plan.plan_id) return;
    const current = currentParams();
    const frozen = plan.input?.parameters;
    if (paramsKey(current) !== paramsKey(frozen)) {
      const differences = parameterDifferences(current, frozen);
      const detail = differences.length
        ? differences.map((item) => `${item.label}：${known(item.previous)} → ${known(item.current)}`).join("；")
        : "规则或冻结范围已经变化";
      $("center-plan-status").insertAdjacentHTML("afterbegin", `<p class="negative">计划已完成，但当前参数已经变化：${esc(detail)}。旧结果不会覆盖当前页面，请重新检查本地数据。</p>`);
      return;
    }
    checked = { params: paramsKey(current), report };
    $("center-preflight-result").innerHTML = renderPreflight(report);
    $("center-warmup-summary").hidden = !report.technical_warmup_explanation;
    $("center-warmup-summary").textContent = report.technical_warmup_explanation || "";
    $("center-submit").disabled = !(report.ready === true || report.status === "ready");
    const tone = report.ready === true || report.status === "ready" ? "positive" : "page-notice";
    $("center-plan-status").insertAdjacentHTML("afterbegin", `<p class="${tone}">${esc(source)}结束，已自动重新预检当前冻结参数；不会自动运行策略。</p>`);
  }
  function schedulePlanRefresh(own) {
    if (planTimer && typeof clearTimeout === "function") clearTimeout(planTimer);
    if (!["queued", "running"].includes(dataPlan?.task?.status) && !gapVerificationActive(dataPlan)) return;
    if (planPolls >= 120) {
      $("center-plan-status").insertAdjacentHTML("afterbegin", '<p class="page-notice">已停止自动刷新以避免无上限轮询。任务仍在后台运行，可稍后手动刷新或通过计划 ID 恢复。</p>');
      return;
    }
    planPolls++;
    if (typeof setTimeout === "function")
      planTimer = setTimeout(() => refreshPlan(own), 2000);
  }
  async function refreshPlan(own = planSequence) {
    const planId = dataPlan?.plan_id;
    if (!planId) return;
    try {
      const updated = await get(`/api/v1/research-data/plans/${encodeURIComponent(planId)}`);
      if (own !== planSequence || dataPlan?.plan_id !== planId) return;
      const previous = dataPlan?.task?.status;
      const previousGapActive = gapVerificationActive(dataPlan);
      showDataPlan(updated);
      if (updated.task?.status === "succeeded" && previous !== "succeeded")
        await recheckCompletedPlan(updated, own);
      else if (previousGapActive && !gapVerificationActive(updated))
        await recheckCompletedPlan(updated, own, "缺口核验任务");
      else schedulePlanRefresh(own);
    } catch (error) {
      if (own === planSequence && $("center-plan-status"))
        $("center-plan-status").insertAdjacentHTML("afterbegin", `<p class="negative">任务状态刷新失败：${esc(error.message)}。后台任务不受影响，可稍后手动刷新。</p>`);
    }
  }
  async function planAction(action) {
    if (busy || !copy || copy.kind !== "daily_signal") return;
    const own = planSequence;
    busy = true;
    setActionState();
    try {
      if (action === "create") {
        const params = currentParams();
        if (!checked || checked.params !== paramsKey(params))
          throw Error("请先检查当前参数的本地数据；参数变化后旧预检不能创建补齐计划。");
        const plan = await get("/api/v1/research-data/plans", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ research_type: copy.kind, parameters: params }),
        });
        if (own !== planSequence) return;
        planPolls = 0;
        showDataPlan(plan);
        return;
      }
      if (!dataPlan) throw Error("请先查看当前参数的补齐计划。");
      if (action === "refresh") return await refreshPlan(own);
      if (action === "verify-gaps") {
        const gap = dataPlan.gap_verification || {};
        if (gap.requires_confirmation !== true || !gap.unverified_gap)
          throw Error("当前计划没有可确认核验的未知交易日缺口，请刷新状态或重新预检。");
        const notice = `确认联网核验 ${gap.unverified_gap} 个缺失日期？计划 ${dataPlan.plan_id}，参数哈希 ${dataPlan.input_sha256}，冻结范围哈希 ${dataPlan.input?.symbols_sha256 || "未记录"}，共 ${dataPlan.input?.resolved_symbols?.length ?? "未知"} 只股票。将访问已配置的数据提供方或官方停牌/交易状态来源；不会重新下载已发布行情、生成K线、修改价格或运行回测。`;
        if (!window.confirm(notice)) return;
        const updated = await get(`/api/v1/research-data/plans/${encodeURIComponent(dataPlan.plan_id)}/verify-gaps`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ version: dataPlan.version, input_sha256: dataPlan.input_sha256, confirm: true }),
        });
        if (own !== planSequence) return;
        planPolls = 0;
        showDataPlan(updated);
        schedulePlanRefresh(own);
        return;
      }
      const retry = action === "retry";
      const verb = retry ? "重试失败分区" : "补齐缺失行情";
      if (retry && dataPlanExecutionSummary(dataPlan).retryable < 1)
        throw Error("当前计划没有真实失败或未处理分区。请重新检查本地数据；如需刷新上游数据，请基于当前参数创建新计划。");
      const detail = retry ? `仅重试 ${dataPlanExecutionSummary(dataPlan).retryable} 个真实失败或未处理项；已发布和已验证项目不会重新下载。` : "";
      const items = dataPlan.items || [];
      const rangeStart = items.map((item) => item.start_date).filter(Boolean).sort()[0] || "未记录";
      const rangeEnd = items.map((item) => item.end_date).filter(Boolean).sort().at(-1) || "未记录";
      const spanDays = items.reduce((total, item) => {
        const start = Date.parse(item.start_date), end = Date.parse(item.end_date);
        return total + (Number.isFinite(start) && Number.isFinite(end) ? Math.floor((end - start) / 86400000) + 1 : 0);
      }, 0);
      const notice = `确认${verb}？操作类型：${retry ? "恢复真实失败或未处理项" : "下载缺失行情"}；计划 ${dataPlan.plan_id}；参数哈希 ${dataPlan.input_sha256}；冻结范围哈希 ${dataPlan.input?.symbols_sha256 || "未记录"}；股票数 ${dataPlan.input?.resolved_symbols?.length ?? "未知"}；日期范围 ${rangeStart} 至 ${rangeEnd}（各项目日期跨度合计 ${spanDays || "未记录"} 日）。将联网下载行情；不会执行缺口证据核验、回测或调用模型。${detail}`;
      if (!window.confirm(notice)) return;
      await get(`/api/v1/research-data/plans/${encodeURIComponent(dataPlan.plan_id)}/${retry ? "retry" : "confirm"}`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ version: dataPlan.version, input_sha256: dataPlan.input_sha256, confirm: true }),
      });
      if (own !== planSequence) return;
      planPolls = 0;
      await refreshPlan(own);
    } catch (error) {
      if (own === planSequence) fail(error, { target: "center-plan-status", focus: true, scroll: true });
    } finally {
      busy = false;
      setActionState();
    }
  }
  async function preflight() {
    if (busy || !copy) return;
    checked = null;
    const own = ++planSequence;
    dataPlan = null;
    planPolls = 0;
    if (planTimer && typeof clearTimeout === "function") clearTimeout(planTimer);
    if ($("center-data-plan")) $("center-data-plan").hidden = true;
    busy = true;
    setActionState();
    if ($("center-action-feedback")) {
      $("center-action-feedback").className = "action-feedback";
      $("center-action-feedback").textContent = "正在检查当前配置的本地数据…";
    }
    $("center-preflight").disabled = true;
    $("center-submit").disabled = true;
    try {
      const params = currentParams();
      freezeCheckedDates(params);
      const p = await get("/api/v1/research-data/preflight", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ research_type: copy.kind, parameters: params }),
      });
      if (own !== planSequence || paramsKey(params) !== paramsKey(currentParams())) return;
      $("center-preflight-result").innerHTML = renderPreflight(p);
      showFeedback("center-action-feedback", p.ready === true || p.status === "ready"
        ? "检查完成：当前数据可以进入提交前核对。"
        : "检查完成：请处理下方问题卡片后重新检查。", { tone: p.ready === true || p.status === "ready" ? "success" : "error" });
      checked = { params: paramsKey(params), report: p };
      $("center-warmup-summary").hidden = !p.technical_warmup_explanation;
      $("center-warmup-summary").textContent = p.technical_warmup_explanation || "";
      $("center-submit").disabled = !(p.ready === true || p.status === "ready");
      if (copy.kind === "daily_signal" && p.complete !== true) {
        $("center-data-plan").hidden = false;
        $("center-plan-create").hidden = false;
        $("center-plan-confirm").hidden = true;
        $("center-plan-retry").hidden = true;
        $("center-plan-refresh").hidden = true;
        $("center-plan-status").innerHTML = '<p>当前预检存在缺口。点击“生成并查看处理计划”只会冻结参数并判断下一步是补行情还是核验证据，不会联网。</p>';
      }
    } catch (e) {
      if (own === planSequence) fail(e, { target: "center-action-feedback", focus: true, scroll: true });
    } finally {
      busy = false;
      setActionState();
    }
  }
  async function submit(event, execute = false) {
    event.preventDefault();
    if (busy || submitted || !copy) return;
    try {
      const params = currentParams();
      if (copy.missing_fields.length && !$("center-missing-confirm").checked)
        throw Error("请明确核对原记录缺失参数的补充值");
      if (
        readinessKinds.has(copy.kind) &&
        (!checked ||
          checked.params !== paramsKey(params) ||
          !(checked.report.ready === true || checked.report.status === "ready"))
      )
        throw Error("请先通过当前参数的数据预检");
      if (!execute && $("center-review")?.querySelector) {
        $("center-review-content").innerHTML =
          `<p>${esc(copy.label)} · ${copy.source_run_id ? "来源 " + esc(copy.source_run_id) : "新建配置"}</p><p>${params.stock_pool_id ? `冻结股票池 ${esc(params.stock_pool_id)} · revision ${esc(params.stock_pool_revision)} · ${copy.scope.length} 只` : `明确股票范围 ${esc((params.symbols || [params.symbol]).join(" "))}`}</p>${copy.kind === "daily_signal" ? `<h4>策略摘要</h4><p>${esc(dailySignalSummary(params, params.stock_pool_id ? copy.scope?.length : params.symbols?.length))}</p>` : ""}${renderValue(params)}<p>成本单位 bp；相对因子权重不是资金百分比。${copy.kind === "daily_signal" ? "信号收盘确认、最早下一交易日开盘尝试；买单当日失效，受限卖出继续重试，期末不强平。" : "执行假设沿用原模型。"}</p>`;
        $("center-review").hidden = false;
        moveTo($("center-review"));
        return;
      }
      if (!window.confirm("确认使用这些参数提交新的" + copy.label + "？"))
        return;
      busy = true;
      setActionState();
      $("center-submit").disabled = true;
      const p = await get(copy.endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(params),
      });
      submitted = true;
      $("center-submit-result").textContent =
        (p.reused ? "已有相同参数与冻结范围的任务，已定位：" : "已提交：") +
        (p.task_id || p.run_id || p.batch_id || "完成") +
        "。可从历史入口查看；不要重复提交。";
      const source = p.task_id
        ? "task"
        : copy.kind === "screen"
          ? "screen"
          : copy.kind === "document_event"
            ? "event"
            : "index";
      const record = p.task_id || p.run_id || p.batch_id;
      if (copy.kind === "daily_signal" && p.task_id) {
        const target = new URLSearchParams({ kind: "daily_signal", submitted: p.task_id });
        location.assign("/backtests/history?" + target.toString());
        return;
      }
      $("center-submitted-link").innerHTML = record
        ? `<a href="/backtests/detail?${esc(new URLSearchParams({ source, record }).toString())}">查看本次运行详情</a> · <a href="/backtests/history">返回历史</a>`
        : '<a href="/backtests/history">查看历史记录</a>';
      $("center-copy-form")
        .querySelectorAll("input,select,textarea,button")
        .forEach((x) => (x.disabled = true));
    } catch (e) {
      fail(e, { target: "center-action-feedback", focus: true, scroll: true });
      setActionState();
    } finally {
      busy = false;
      setActionState();
    }
  }
  async function init() {
    if ($("overview-pool")) {
      get("/api/v1/research-dashboard?page_size=1")
        .then((p) => {
          const fields = {
            announcements: "窗口公告",
            financial_metrics: "财务资料",
            accepted_events: "已接受事件",
            data_gaps: "数据缺口",
          };
          $("overview-pool").innerHTML =
            `<p>${esc(p.pool.name)} · revision ${esc(p.context.pool_revision)} · ${esc(p.symbols.length)} 只</p><p>${esc(p.context.window_start)} → ${esc(p.context.as_of)} · ${esc(p.context.timezone)}；当前本地状态，非历史重建。</p><div class="entry-grid">${Object.entries(
              fields,
            )
              .map(
                ([key, label]) =>
                  `<div class="entry-card"><span>${label}</span><h3>${esc(known(p.sections[key]?.total))}${p.sections[key]?.truncated ? '<small class="truncated-badge">截断</small>' : ""}</h3></div>`,
              )
              .join(
                "",
              )}</div><p>复用看板当前窗口；本地无记录不代表没有公告、事件或风险。</p>`;
        })
        .catch((e) => {
          $("overview-pool").textContent =
            "默认股票池摘要暂不可用：" +
            e.message +
            "。请在数据与股票池核对范围。";
        });
    }
    if ($("open-stock-form"))
      $("open-stock-form").addEventListener("submit", (e) => {
        e.preventDefault();
        const code = $("open-stock-code").value;
        if (/^[0-9]{6}$/.test(code)) location.assign("/stocks/" + code);
      });
    if ($("overview-runs")) {
      for (const [id, q] of [
        ["overview-runs", "page_size=5"],
        ["overview-tasks", "status=running&page_size=5"],
      ])
        get("/api/v1/run-center?" + q)
          .then((p) => {
            $(id).innerHTML = table(p.items);
          })
          .catch((e) => {
            $(id).textContent = e.message;
          });
    }
    if (!$("center-history")) return;
    const query = new URLSearchParams(location.search);
    const onHistory = location.pathname.endsWith("/history");
    for (const link of document.querySelectorAll?.(".section-links a") || []) {
      if (link.getAttribute("href") === (onHistory ? "/backtests/history" : "/backtests"))
        link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    submittedTaskId = query.get("submitted");
    const configKind = location.pathname.endsWith("/factors")
      ? "factor_lab"
      : location.pathname.endsWith("/daily-signals")
        ? "daily_signal"
        : location.pathname.endsWith("/new")
          ? "factor_backtest"
          : null;
    if ($("center-types"))
      $("center-types").hidden =
        location.pathname !== "/backtests" ||
        query.has("kind") ||
        query.has("status") ||
        query.has("page");
    if ($("center-event-entry"))
      $("center-event-entry").hidden = $("center-types").hidden;
    if (location.pathname.endsWith("/detail")) {
      $("center-history").hidden = true;
      $("center-detail").hidden = false;
      $("center-page-description").textContent = "查看本次运行的身份、结果、数据限制与已保存证据。";
      await detail(query);
    } else if (location.pathname.endsWith("/configure") || configKind) {
      $("center-history").hidden = true;
      $("center-configure").hidden = false;
      $("center-copy-form").addEventListener("input", invalidate);
      $("center-copy-form").addEventListener("submit", submit);
      $("center-preflight").addEventListener("click", preflight);
      $("center-jump-issue").addEventListener("click", jumpToCurrentIssue);
      $("center-plan-create").addEventListener("click", () => planAction("create"));
      $("center-plan-confirm").addEventListener("click", () => planAction("confirm"));
      $("center-plan-retry").addEventListener("click", () => planAction("retry"));
      $("center-plan-verify-gaps").addEventListener("click", () => planAction("verify-gaps"));
      $("center-plan-refresh").addEventListener("click", () => planAction("refresh"));
      $("center-copy-form").addEventListener("change", (event) => {
        const row = event.target.closest?.(".signal-rule-row");
        if (row && event.target.matches?.("[data-rule-kind]")) {
          const kind = event.target.value;
          const cross = ["ma_cross", "macd_cross"].includes(kind);
          const operator = row.querySelector("[data-rule-operator]");
          operator.value = cross ? "cross_above" : "above";
          if (["rsi_threshold", "atr_threshold", "bollinger"].includes(kind)) row.querySelector("[data-rule-window]").value = kind === "bollinger" ? 20 : 14;
          if (kind === "rsi_threshold") row.querySelector("[data-rule-threshold]").value = 50;
          if (kind === "atr_threshold") row.querySelector("[data-rule-threshold]").value = "";
        }
        invalidate();
      });
      $("center-execute").addEventListener("click", (e) => submit(e, true));
      $("center-review-cancel").addEventListener("click", () => {
        $("center-review").hidden = true;
      });
      await configure(query, configKind);
    } else {
      if (
        location.pathname === "/backtests" &&
        !query.has("kind") &&
        !query.has("status") &&
        !query.has("page")
      ) {
        $("center-history").hidden = true;
        return;
      }
      $("center-title").textContent = "研究与回测历史";
      $("center-page-description").textContent = "按类型和状态查找运行；刚提交的任务会在列表前单独显示。";
      if (submittedTaskId) submittedTaskPolls = 0;
      for (const k of ["kind", "status"])
        $("center-" + k).value = query.get(k) || "";
      if (submittedTaskId) $("center-kind").value = "daily_signal";
      $("center-list").addEventListener("click", async (event) => {
        const button = event.target.closest?.("[data-delete-backtest]");
        if (!button || button.disabled) return;
        const { source, record, runId, label } = button.dataset;
        if (!window.confirm(`确认永久删除${label} ${runId}？该运行的历史记录、报告及下载文件将无法恢复；操作审计会保留。排队或运行中的任务不能删除。`)) return;
        button.disabled = true;
        const feedback = $("center-history-feedback");
        feedback.textContent = "正在删除…";
        try {
          const query = new URLSearchParams({ source, record });
          await get(`/api/v1/run-center/record?${query}`, {
            method: "DELETE", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ expected_run_id: runId }),
          });
          if (submittedTaskId === record) {
            submittedTaskId = null;
            $("center-submitted-task").innerHTML = "";
          }
          feedback.textContent = `已删除 ${label} ${runId} 的记录与报告。`;
          if (page > 1 && total % 20 === 1) page--;
          await history();
        } catch (error) {
          button.disabled = false;
          feedback.textContent = `删除失败：${error.message}`;
        }
      });
      $("center-submitted-task").addEventListener("click", async (event) => {
        if (event.target.closest?.("[data-refresh-daily-task]")) {
          submittedTaskPolls = 0;
          $("center-task-feedback").textContent = "";
          await history();
          return;
        }
        if (!event.target.closest?.("[data-cancel-daily-task]") || !submittedTaskId) return;
        const taskId = submittedTaskId;
        if (!window.confirm(`确认取消仍在等待中的回测任务 ${taskId}？如果已开始运行，将不会中断。`)) return;
        try {
          await get(`/api/v1/daily-signal-strategies/${encodeURIComponent(taskId)}/cancel`, { method: "POST" });
          if (submittedTaskId === taskId) {
            $("center-task-feedback").textContent = "";
            await history();
          }
        } catch (error) {
          if (submittedTaskId === taskId) fail(error, { target: "center-task-feedback", focus: true, scroll: false });
        }
      });
      page = Math.max(1, Math.min(10000, Number(query.get("page")) || 1));
      $("center-filters").addEventListener("submit", (e) => {
        e.preventDefault();
        if ($("center-kind").value !== "daily_signal") {
          submittedTaskId = null;
          if (submittedTaskTimer && typeof clearTimeout === "function") clearTimeout(submittedTaskTimer);
          $("center-submitted-task").innerHTML = "";
        }
        page = 1;
        history();
      });
      $("center-prev").addEventListener("click", () => {
        if (page > 1) {
          page--;
          history();
        }
      });
      $("center-next").addEventListener("click", () => {
        if (page * 20 < total) {
          page++;
          history();
        }
      });
      await history();
    }
  }
  init().catch(fail);
  return {
    history,
    detail,
    preflight,
    submit,
    configure,
    currentParams,
    factorName,
    strategyName,
    termHelp,
    wireTermHelp,
  };
})();
