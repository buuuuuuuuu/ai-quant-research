(() => {
  const root = document.querySelector("main.hb");
  const demo = root.dataset.demo === "1";
  const $ = id => document.getElementById("hb-" + id);
  const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
  const fmt = n => Number.isFinite(n) ? n.toFixed(1) : "—";
  const pct = n => Number.isFinite(n) ? (n > 0 ? "+" : "") + n.toFixed(2) + "%" : "—";
  const pp = (cur, prev) => {
    if (!Number.isFinite(cur) || !Number.isFinite(prev)) return "较昨日 —";
    const diff = cur - prev;
    if (diff === 0) return "较昨日 0.0 个百分点";
    return `较昨日${diff > 0 ? "上升" : "下降"} ${Math.abs(diff).toFixed(1)} 个百分点`;
  };
  const tone = n => n > 0 ? "up" : n < 0 ? "down" : "";
  const SAMPLE_PAGE = 50;
  const IND_PAGE = 20;

  let payload = null, range = 30, sampleFilter = "all", rev = 0;
  let sampleShown = SAMPLE_PAGE, indShown = IND_PAGE;

  function linkUrl(path, day) {
    const q = new URLSearchParams();
    if (demo) q.set("demo", "true");
    if (day) q.set("day", day);
    const qs = q.toString();
    return qs ? `${path}?${qs}` : path;
  }

  function syncLinks(day) {
    if ($("back")) $("back").href = linkUrl("/market/heat", day);
    if ($("quality-link")) $("quality-link").href = linkUrl("/market/heat/quality", day);
  }

  async function api(path, params={}, init={}) {
    const q = new URLSearchParams(params);
    if (demo) q.set("demo", "true");
    const res = await fetch(path + "?" + q, {cache:"no-store", ...init});
    if (res.status === 401) throw Error("登录已过期，请重新登录。");
    const json = await res.json();
    if (!res.ok) throw Error(json.detail || "读取失败");
    return json;
  }

  function renderKpis(d, prevPt) {
    const m20 = d.ma20 || {}, m60 = d.ma60 || {}, hi = d.high252 || {}, lo = d.low60 || {};
    const covTag = m => m.coverage_status === "insufficient_sample" || m.coverage_status === "unavailable"
      ? ` · ${m.coverage_label || "样本不足"}`
      : (m.coverage_status === "low_coverage" ? ` · ${m.coverage_label || "覆盖不足"}` : "");
    const cards = [
      ["站上 MA20 占比", m20.rate != null ? fmt(m20.rate) + "%" : "—",
        `${m20.numerator ?? "—"}/${m20.denominator ?? "—"}（覆盖 ${fmt(m20.coverage)}%${covTag(m20)}）`,
        pp(m20.rate, prevPt?.ma20_rate)],
      ["站上 MA60 占比", m60.rate != null ? fmt(m60.rate) + "%" : "—",
        `${m60.numerator ?? "—"}/${m60.denominator ?? "—"}（覆盖 ${fmt(m60.coverage)}%${covTag(m60)}）`,
        pp(m60.rate, prevPt?.ma60_rate)],
      ["60 日新低家数", lo.count != null ? String(lo.count) : "—",
        `有效 ${lo.denominator ?? "—"} 家（覆盖 ${fmt(lo.coverage)}%${covTag(lo)}，不含平价与停牌）`,
        lo.rate != null ? `占比 ${fmt(lo.rate)}%` : "历史不足"],
      ["252 日新高家数", hi.count != null ? String(hi.count) : "—",
        `有效 ${hi.denominator ?? "—"} 家（覆盖 ${fmt(hi.coverage)}%${covTag(hi)}，不含平价与停牌）`,
        hi.rate != null ? `占比 ${fmt(hi.rate)}%` : "历史不足"],
    ];
    $("kpis").innerHTML = cards.map(([k, v, frac, sub]) =>
      `<div><span>${esc(k)}</span><strong>${esc(v)}</strong><small>${esc(frac)} · ${esc(sub)}</small></div>`
    ).join("");
  }

  function drawCharts(series) {
    for (const b of $("range").children) b.setAttribute("aria-pressed", String(+b.dataset.range === range));
    let rows = (series || []).slice(-range);
    if ($("div-only").checked) rows = rows.filter(r => r.index_up_median_down);
    const divDays = (series || []).filter(r => r.index_up_median_down);
    $("div-days").innerHTML = divDays.length
      ? '<span class="heat-muted">指数涨而中位数跌：</span>' + divDays.slice(-10).map(r => `<button type="button" class="hb-div-btn" data-jump="${esc(r.date)}">${esc(r.date)}</button>`).join("")
      : '<span class="heat-muted">当前窗口无“指数涨、中位数跌”背离日。</span>';
    if (!rows.length || !window.WorkbenchCharts) {
      $("ma-chart").innerHTML = '<p class="heat-note">当前筛选暂无可绘制数据。</p>';
      $("ret-chart").innerHTML = '<p class="heat-note">当前筛选暂无可绘制数据。</p>';
      return;
    }
    window.WorkbenchCharts.draw(
      $("ma-chart"), (series || []).slice(-range), "date",
      [
        {key:"ma20_rate", label:"MA20 %", color:"#dc394a", format:fmt},
        {key:"ma60_rate", label:"MA60 %", color:"#377aff", format:fmt},
      ],
      {title:"站上均线占比 %", axisFormatter:v=>fmt(v)+"%", resetOnEscape:true, onSelect:day=>load(day)}
    );
    window.WorkbenchCharts.draw(
      $("ret-chart"), rows, "date",
      [
        {key:"benchmark_change", label:"沪深300 %", color:"#377aff", format:pct},
        {key:"median_change", label:"个股中位数 %", color:"#d97706", format:pct},
      ],
      {title:"指数 vs 等权中位数 %", axisFormatter:pct, resetOnEscape:true, onSelect:day=>load(day)}
    );
  }

  function renderIndustries(d) {
    const ib = d.industry_breadth || {};
    $("ind-badge").textContent = `上涨 ${ib.up_count ?? 0}/${ib.total_count ?? 0} 个行业（${ib.rate != null ? fmt(ib.rate) + "%" : "—"}）`;
    const allRows = ib.rows || [];
    if (!allRows.length) {
      $("industries").innerHTML = '<p class="heat-note">暂无行业分类行情。</p>';
      $("ind-pager").innerHTML = "";
      return;
    }
    const vis = allRows.slice(0, indShown);
    $("industries").innerHTML = `<table><thead><tr><th>行业</th><th>有效成员</th><th>等权涨跌</th><th>状态</th></tr></thead><tbody>` +
      vis.map(r => `<tr><td>${esc(r.industry)}</td><td>${r.member_count}</td><td class="${tone(r.equal_weight_change)}">${pct(r.equal_weight_change)}</td><td>${r.is_up ? "上涨" : "下跌/持平"}</td></tr>`).join("") +
      `</tbody></table>`;
    $("ind-pager").innerHTML = allRows.length > vis.length
      ? `<span class="heat-muted">已显示 ${vis.length}/${allRows.length} 个行业</span> <button type="button" data-ind-more="page">加载更多</button> <button type="button" data-ind-more="all">展开全部</button>`
      : `<span class="heat-muted">已全部显示（共 ${allRows.length} 个行业）</span>`;
  }

  function setBackfillButtonsDisabled(disabled) {
    for (const id of ["backfill-btn", "backfill-run", "backfill-retry", "backfill-bg"]) {
      if ($(id)) $(id).disabled = disabled;
    }
  }

  function metricCovLabel(metric) {
    if (metric && metric.coverage_label) return metric.coverage_label;
    const st = metric && metric.coverage_status;
    if (st === "ok" || st === "sufficient") return "覆盖充足";
    if (st === "low_coverage") return "覆盖不足";
    return "样本不足";
  }

  function renderCoverageProgress(d) {
    if (!$("cov-metrics")) return;
    const plan = d.backfill_plan || {};
    const st = d.backfill_state || {};
    const totalSec = plan.security_count ?? d.target_count ?? 0;
    const coveredSec = plan.covered_security_count ?? st.completed_count ?? 0;
    const pendingSec = plan.uncovered_security_count ?? st.pending_count ?? Math.max(0, totalSec - coveredSec);
    const m20 = d.ma20 || {}, m60 = d.ma60 || {}, lo = d.low60 || {}, hi = d.high252 || {};
    const cards = [
      ["目标证券数", String(totalSec), `已覆盖 ${coveredSec} · 待补齐 ${pendingSec}`],
      ["MA20 覆盖率", m20.coverage != null ? fmt(m20.coverage) + "%" : "—", metricCovLabel(m20)],
      ["MA60 覆盖率", m60.coverage != null ? fmt(m60.coverage) + "%" : "—", metricCovLabel(m60)],
      ["60日新低覆盖率", lo.coverage != null ? fmt(lo.coverage) + "%" : "—", metricCovLabel(lo)],
      ["252日新高覆盖率", hi.coverage != null ? fmt(hi.coverage) + "%" : "—", metricCovLabel(hi)],
    ];
    $("cov-metrics").innerHTML = cards.map(([k, v, sub]) =>
      `<div><span>${esc(k)}</span><strong>${esc(v)}</strong><small>${esc(sub)}</small></div>`
    ).join("");
    const badge = $("cov-overall-badge");
    if (badge) {
      const refCov = Number.isFinite(m20.coverage) ? m20.coverage : null;
      badge.textContent = refCov != null
        ? `当前MA20覆盖 ${fmt(refCov)}%（${metricCovLabel(m20)}）· 目标 ≥ 90%`
        : "目标有效覆盖 ≥ 90%（严禁缩小分母）";
    }
    const skipCounts = st.skipped_reason_counts || {};
    const skipParts = Object.entries(skipCounts).map(([k, v]) => {
      const lbl = {new_ipo_insufficient:"次新不足", suspended:"停牌", no_data:"无数据", api_failure:"接口失败"}[k] || k;
      return `${lbl} ${v}`;
    }).join("、");
    const dbBudget = d.disk_budget || plan.disk_budget;
    const diskText = dbBudget
      ? ` · 磁盘可用 ${dbBudget.free_mb} MB（${dbBudget.ok ? "满足补齐要求" : "空间不足已阻止"}）`
      : "";
    if ($("cov-detail")) {
      $("cov-detail").textContent =
        `成功 ${st.completed_count ?? 0} · 跳过 ${st.skipped_count ?? 0}` +
        (skipParts ? `（${skipParts}）` : "") +
        ` · 失败 ${st.failed_count ?? 0} · 重试耗尽 ${st.exhausted_count ?? 0}` +
        ` · 当前批次 ${st.current_batch ?? "—"} · 预计剩余 ${st.remaining_batches ?? 0} 批 · 最近执行 ${st.last_run_at || "—"}` +
        diskText;
    }
    const fBox = $("cov-failures");
    const fList = st.failed_details || [];
    if (fBox) {
      fBox.hidden = !fList.length;
      if (fList.length) {
        fBox.innerHTML = `<table><thead><tr><th>代码</th><th>分类</th><th>原因</th><th>可重试</th></tr></thead><tbody>` +
          fList.slice(0, 20).map(item =>
            `<tr><td>${esc(item.symbol)}</td><td>${esc(item.classification || "—")}</td><td>${esc(item.error || "—")}</td><td>${item.retryable ? "是" : (item.exhausted ? "否（已达上限）" : "否")}</td></tr>`
          ).join("") + `</tbody></table>`;
      } else {
        fBox.innerHTML = "";
      }
    }
  }

  let backfillRev = 0;

  function renderPlan(d, syncControls = true) {
    renderCoverageProgress(d);
    const plan = d.backfill_plan || {};
    const dbBudget = d.disk_budget || plan.disk_budget;
    const covLine = plan.covered_security_count != null
      ? `（达标 ${plan.covered_security_count}/${plan.security_count ?? "—"} 只，缺口 ${plan.uncovered_security_count ?? 0} 只）`
      : "";
    const winLine = plan.window_start && plan.window_end
      ? ` · 目标窗口 ${plan.window_start} ~ ${plan.window_end}`
      : "";
    const modeLabel = {incremental:"增量补齐（仅缺口）", resync:"重新同步（全量）"}[plan.mode] || "增量补齐（仅缺口）";
    const budgetWarn = dbBudget && !dbBudget.ok
      ? `<p class="heat-warn"><strong>磁盘预警</strong>：${esc(dbBudget.reason || "空间不足，已阻止补齐执行。")}</p>`
      : "";
    $("plan").innerHTML = `<p><strong>复权口径</strong>：${esc(plan.price_basis || "qfq")}（不混用不同来源与复权版本） · <strong>计划模式</strong>：${esc(modeLabel)}${esc(winLine)}</p>
      <p><strong>当前日线来源</strong>：${esc(plan.source || "本地 published_daily_bar JOIN security_master")}</p>
      <p><strong>覆盖进度</strong>：${esc(plan.available_days ?? "—")} / ${esc(plan.target_days ?? 252)} 天 · 证券 ${esc(plan.security_count ?? "—")} 只${esc(covLine)}${plan.earliest_date ? `（${esc(plan.earliest_date)} ~ ${esc(plan.latest_date)}）` : ""}</p>
      <p><strong>预计规模</strong>：${plan.estimated_rows != null ? `约 ${plan.estimated_rows.toLocaleString("zh-CN")} 行 · ${plan.estimated_disk_mb ?? "—"} MB · ${plan.estimated_batches ?? "—"} 批（峰值内存约 ${plan.estimated_peak_ram_mb ?? 256} MB）` : "—"}</p>
      ${budgetWarn}
      <p><strong>说明</strong>：${esc(plan.note || "补齐历史日线需明确确认后按批次增量执行，本页绝不自动下载。")}</p>`;
    const st = d.backfill_state;
    const winMismatch = Boolean(
      st && st.confirmed && plan.window_start && plan.window_end && (
        (st.start_date && st.start_date !== plan.window_start) ||
        (st.end_date && st.end_date !== plan.window_end) ||
        (st.target_days != null && plan.target_days != null && Number(st.target_days) !== Number(plan.target_days))
      )
    );
    if ($("backfill-progress") && st) {
      const labelMap = {idle:"未确认", planned:"已确认待执行", running:"执行中", paused:"已暂停", partial:"队列部分完成/有未覆盖项", failed:"失败待重试", complete:"已完成"};
      const stMode = {incremental:"增量补齐", resync:"重新同步"}[st.mode] || "增量补齐";
      const partInfo = st.failed_partition_count ? `（失败分区 ${st.failed_partition_count} 个）` : "";
      const skipInfo = st.skipped_count ? ` · 跳过 ${st.skipped_count} 只` : "";
      const exCount = Number(st.exhausted_count || 0);
      const exInfo = exCount ? ` · 重试耗尽 ${exCount} 只` : "";
      const uncovCount = Number(st.uncovered_security_count ?? plan.uncovered_security_count ?? 0);
      const queueDone = Boolean(
        st.queue_done ?? ((st.pending_count ?? 0) === 0 && (st.failed_count ?? 0) === 0 && (st.failed_partition_count ?? 0) === 0)
      );
      const hasGap = uncovCount > 0 || Number(st.skipped_count || 0) > 0 || exCount > 0;
      const effectiveStatus = (st.status === "complete" && (st.all_covered === false || hasGap))
        ? "partial"
        : st.status;
      const label = labelMap[effectiveStatus] || effectiveStatus;
      const uncovInfo = (queueDone && hasGap)
        ? ` · 队列已执行完毕，但仍有未覆盖项（实际未覆盖 ${uncovCount} 只）`
        : "";
      const retryInfo = st.retry_batches ? ` · 重试队列 ${st.retry_batches} 批` : "";
      const mismatchInfo = winMismatch
        ? ` · 当前窗口与已确认计划（${st.start_date || "—"} ~ ${st.end_date || "—"}）不一致，请先重新点击「确认补齐计划」`
        : "";
      $("backfill-progress").textContent = (!st.confirmed || st.status === "idle")
        ? "断点状态：未确认补齐计划（请先点击「确认补齐计划」锁定窗口与批大小后再执行下载）。"
        : `断点状态：${label} · ${stMode} · 每批 ${st.batch_size} 只 · 已完成 ${st.completed_count ?? 0}/${st.total_symbols ?? 0} 只 · 待处理 ${st.pending_count ?? 0} 只${skipInfo} · 失败 ${st.failed_count ?? 0} 只${partInfo}${exInfo} · 剩余 ${st.remaining_batches ?? 0} 批${retryInfo}${uncovInfo}${mismatchInfo}`;
      if (syncControls && $("batch-size") && st.confirmed && document.activeElement !== $("batch-size")) {
        $("batch-size").value = String(st.batch_size);
      }
      if (syncControls && $("sync-mode") && st.confirmed && document.activeElement !== $("sync-mode") && st.mode) {
        $("sync-mode").value = st.mode;
      }
    }
    const isConfirmed = Boolean(st && st.confirmed);
    const diskBlocked = Boolean(dbBudget && !dbBudget.ok);
    const bgRunning = Boolean(d.backfill_background_running === true || st?.status === "running");
    if ($("backfill-btn")) {
      $("backfill-btn").disabled = bgRunning;
    }
    if ($("backfill-retry") && st) {
      $("backfill-retry").hidden = !(st.failed_count > 0);
      $("backfill-retry").disabled = !isConfirmed || winMismatch || diskBlocked || bgRunning;
    }
    const selMode = $("sync-mode")?.value || "incremental";
    const hasWork = Boolean(st && ((st.pending_count ?? 0) > 0 || (st.failed_count ?? 0) > 0));
    const hasExhausted = Boolean(st && Number(st.exhausted_count || 0) > 0);
    const hasSkipped = Boolean(st && Number(st.skipped_count || 0) > 0);
    const hasUncovered = Number(st?.uncovered_security_count ?? plan.uncovered_security_count ?? 0) > 0;
    const isAllCovered = Boolean(st && st.status === "complete" && st.all_covered !== false && !hasWork && !hasExhausted && !hasSkipped && !hasUncovered);
    const noWork = selMode === "incremental" && (
      (plan.status === "complete" && !hasUncovered) || isAllCovered
    );
    if ($("backfill-run") && plan) {
      $("backfill-run").disabled = !isConfirmed || winMismatch || noWork || diskBlocked || bgRunning;
    }
    if ($("backfill-bg") && plan) {
      $("backfill-bg").disabled = !isConfirmed || winMismatch || noWork || diskBlocked || bgRunning;
    }
    if ($("backfill-pause")) {
      $("backfill-pause").hidden = !bgRunning;
      $("backfill-pause").disabled = !bgRunning;
    }
    if (!demo && bgRunning) ensurePolling();
  }

  let pollTimer = null;
  let wasBgRunning = false;
  let lastBgError = "";

  function stopPolling() {
    if (pollTimer !== null) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function ensurePolling() {
    if (demo || pollTimer !== null) return;
    wasBgRunning = true;
    pollTimer = setTimeout(async () => {
      pollTimer = null;
      const ticket = rev;
      try {
        const bg = await api("/api/v1/market-heat/breadth/backfill/status");
        if (ticket !== rev || !payload) return;
        const stillRunning = Boolean(bg.background_running);
        payload.backfill_background_running = stillRunning;
        payload.backfill_pause_requested = Boolean(bg.pause_requested);
        if (bg.state) payload.backfill_state = bg.state;
        if (bg.background_error) {
          lastBgError = `后台补齐异常：${bg.background_error}`;
          $("error").textContent = lastBgError;
        }
        renderPlan(payload);
        if (stillRunning) {
          ensurePolling();
        } else if (wasBgRunning) {
          wasBgRunning = false;
          $("backfill-msg").textContent = lastBgError
            ? "后台补齐已异常停止，正在刷新最新市场广度覆盖率…"
            : "后台补齐已停止，正在重新计算最新市场广度覆盖率…";
          await load(payload.date || "", {preserveError: Boolean(lastBgError)});
        }
      } catch (e) {
        if (ticket !== rev) return;
        lastBgError = `读取后台进度失败：${e.message}`;
        $("error").textContent = lastBgError;
        wasBgRunning = false;
      }
    }, 2000);
  }

  function renderSamples(d) {
    for (const b of $("sfilter").children) b.setAttribute("aria-pressed", String(b.dataset.sf === sampleFilter));
    const indCov = d.industry_breadth?.coverage != null ? ` · 历史行业覆盖 ${d.industry_breadth.coverage.toFixed(1)}%` : "";
    $("scope").textContent = `${d.scope_note || ""} · 复权口径：${d.price_basis || "qfq"} · 目标 ${d.target_count ?? 0} 只${indCov}`;
    let rows = d.samples || [];
    if (sampleFilter === "excluded") rows = rows.filter(r => !r.included);
    else if (sampleFilter === "high252") rows = rows.filter(r => r.is_high252 === true);
    else if (sampleFilter === "low60") rows = rows.filter(r => r.is_low60 === true);
    if (!rows.length) {
      $("samples").innerHTML = '<p class="heat-note">当前筛选条件下无样本。</p>';
      $("samples-pager").innerHTML = "";
      return;
    }
    const vis = rows.slice(0, sampleShown);
    $("samples").innerHTML = `<table><thead><tr><th>股票</th><th>行业</th><th>涨跌</th><th>MA20</th><th>MA60</th><th>252高 / 60低</th><th>纳入 / 排除原因</th></tr></thead><tbody>` +
      vis.map(r => `<tr>
        <td>${esc(r.name)} <small class="heat-muted">${esc(r.code)}</small>${r.is_st?" ST":""}</td>
        <td>${esc(r.industry || "—")}${r.industry_in_history === false && r.industry ? ' <small class="heat-muted">参考</small>' : ""}</td>
        <td class="${tone(r.change)}">${pct(r.change)}</td>
        <td>${r.above_ma20 == null ? "—" : (r.above_ma20 ? "站上" : "未站上")}</td>
        <td>${r.above_ma60 == null ? "—" : (r.above_ma60 ? "站上" : "未站上")}</td>
        <td>${r.is_high252 ? "新高" : "—"} / ${r.is_low60 ? "新低" : "—"}</td>
        <td>${r.included ? "完整纳入" : esc((r.exclude_reasons || []).join("；"))}</td>
      </tr>`).join("") + `</tbody></table>`;
    $("samples-pager").innerHTML = rows.length > vis.length
      ? `<span class="heat-muted">已显示 ${vis.length}/${rows.length} 只</span> <button type="button" data-sample-more="page">加载更多</button> <button type="button" data-sample-more="all">展开全部</button>`
      : `<span class="heat-muted">已全部显示（共 ${rows.length} 只）</span>`;
  }

  async function load(day="", {preserveError = false} = {}) {
    const ticket = ++rev;
    backfillRev++;
    stopPolling();
    payload = null;
    setBackfillButtonsDisabled(true);
    if (!preserveError) {
      lastBgError = "";
      $("error").textContent = "";
    } else if (lastBgError) {
      $("error").textContent = lastBgError;
    }
    $("status").textContent = "读取广度数据…";
    try {
      const res = await api("/api/v1/market-heat/breadth", day ? {day, days:90} : {days:90});
      if (ticket !== rev) return;
      payload = res;
      sampleShown = SAMPLE_PAGE;
      indShown = IND_PAGE;
      $("status").textContent = "";
      if (res.dates?.length) {
        $("date").hidden = false;
        $("date").replaceChildren(...res.dates.slice().reverse().map(d => new Option(d, d)));
        $("date").value = res.date;
      } else {
        $("date").hidden = true;
      }
      syncLinks(res.date || day || "");
      const prevPt = res.history?.length >= 2 ? res.history[res.history.length - 2] : null;
      const noteParts = [res.note || ""];
      if (res.coverage_note && !noteParts[0].includes(res.coverage_note)) noteParts.push(res.coverage_note);
      if (res.benchmark_note && !noteParts[0].includes(res.benchmark_note)) noteParts.push(res.benchmark_note);
      const mergedNote = noteParts.filter(Boolean).join(" ");
      $("note").hidden = !mergedNote;
      $("note").textContent = mergedNote;
      renderKpis(res, prevPt);
      drawCharts(res.history);
      renderIndustries(res);
      renderPlan(res);
      renderSamples(res);
      if (preserveError && lastBgError) {
        $("error").textContent = lastBgError;
      }
    } catch (e) {
      if (ticket === rev) {
        payload = null;
        setBackfillButtonsDisabled(true);
        $("status").textContent = "";
        $("error").textContent = e.message;
      }
    }
  }

  $("date").onchange = () => load($("date").value);
  $("div-only").onchange = () => payload && drawCharts(payload.history);
  $("div-days").onclick = e => {
    const b = e.target.closest("[data-jump]");
    if (b) load(b.dataset.jump);
  };
  $("range").onclick = e => {
    const b = e.target.closest("[data-range]");
    if (b && payload) { range = +b.dataset.range; drawCharts(payload.history); }
  };
  $("sfilter").onclick = e => {
    const b = e.target.closest("[data-sf]");
    if (b && payload) { sampleFilter = b.dataset.sf; sampleShown = SAMPLE_PAGE; renderSamples(payload); }
  };
  $("samples-pager").onclick = e => {
    const b = e.target.closest("[data-sample-more]");
    if (!b || !payload) return;
    if (b.dataset.sampleMore === "all") sampleShown = (payload.samples || []).length;
    else sampleShown += SAMPLE_PAGE;
    renderSamples(payload);
  };
  $("ind-pager").onclick = e => {
    const b = e.target.closest("[data-ind-more]");
    if (!b || !payload) return;
    if (b.dataset.indMore === "all") indShown = (payload.industry_breadth?.rows || []).length;
    else indShown += IND_PAGE;
    renderIndustries(payload);
  };
  async function callBackfill(body, confirmText) {
    if (!payload) return;
    if (!confirm(confirmText)) return;
    const loadTicket = rev;
    const postTicket = ++backfillRev;
    lastBgError = "";
    $("error").textContent = "";
    try {
      const res = await api("/api/v1/market-heat/breadth/backfill", {}, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body),
      });
      if (loadTicket !== rev || postTicket !== backfillRev || !payload) return;
      $("backfill-msg").textContent = res.message || "已更新补齐状态";
      if (res.state) payload.backfill_state = res.state;
      if (res.plan) payload.backfill_plan = res.plan;
      if (res.background_running !== undefined) {
        payload.backfill_background_running = Boolean(res.background_running);
      }
      if (res.pause_requested !== undefined) {
        payload.backfill_pause_requested = Boolean(res.pause_requested);
      }
      renderPlan(payload);
      if (res.background_running) {
        ensurePolling();
      }
    } catch (e) {
      if (loadTicket !== rev || postTicket !== backfillRev) return;
      $("error").textContent = e.message;
    }
  }
  const currentMode = () => $("sync-mode")?.value || "incremental";
  const windowParams = () => {
    const p = payload?.backfill_plan || {};
    const out = {};
    if (p.window_start) out.start_date = p.window_start;
    if (p.window_end) out.end_date = p.window_end;
    if (p.target_days) out.target_days = p.target_days;
    return out;
  };
  if (!demo && $("sync-mode")) {
    $("sync-mode").onchange = () => payload && renderPlan(payload, false);
  }
  if (!demo && $("backfill-btn")) {
    $("backfill-btn").onclick = () => {
      const size = Math.max(10, Math.min(200, +($("batch-size")?.value || 50)));
      const mode = currentMode();
      const label = mode === "resync" ? "全量重新同步" : "增量补齐（仅缺口）";
      callBackfill({confirm: true, batch_size: size, mode, ...windowParams()}, `确认生成每批 ${size} 只的${label}计划？不会立即发起联网下载。`);
    };
  }
  if (!demo && $("backfill-run")) {
    $("backfill-run").onclick = () => {
      const size = Math.max(10, Math.min(200, +($("batch-size")?.value || 50)));
      const mode = currentMode();
      const allowNet = Boolean($("allow-net")?.checked);
      if (!allowNet) {
        $("error").textContent = "请先勾选「允许联网同步」并确认后再执行下载。";
        return;
      }
      const label = mode === "resync" ? "全量重新同步" : "增量补齐";
      callBackfill({confirm: true, batch_size: size, mode, ...windowParams(), execute: true, allow_network: true, max_batches: 1}, `确认联网执行下一批（最多 ${size} 只）${label}？`);
    };
  }
  if (!demo && $("backfill-bg")) {
    $("backfill-bg").onclick = () => {
      const size = Math.max(10, Math.min(200, +($("batch-size")?.value || 50)));
      const mode = currentMode();
      const allowNet = Boolean($("allow-net")?.checked);
      if (!allowNet) {
        $("error").textContent = "请先勾选「允许联网同步」并确认后再启动后台补齐。";
        return;
      }
      callBackfill({confirm: true, action: "start_background", batch_size: size, mode, ...windowParams(), execute: true, allow_network: true}, `确认在后台按每批 ${size} 只连续执行补齐？（可随时点击「暂停」）`);
    };
  }
  if (!demo && $("backfill-pause")) {
    $("backfill-pause").onclick = () => {
      callBackfill({confirm: true, action: "pause"}, "确认暂停后台历史日线补齐？（当前批次完成后停止）");
    };
  }
  if (!demo && $("backfill-retry")) {
    $("backfill-retry").onclick = () => {
      const size = Math.max(10, Math.min(200, +($("batch-size")?.value || 50)));
      const mode = currentMode();
      const allowNet = Boolean($("allow-net")?.checked);
      if (!allowNet) {
        $("error").textContent = "请先勾选「允许联网同步」并确认后再重试失败股票。";
        return;
      }
      callBackfill({confirm: true, batch_size: size, mode, ...windowParams(), execute: true, allow_network: true, retry_only: true, max_batches: 1}, "确认仅重试失败股票？");
    };
  }
  load(root.dataset.day || "");
})();
