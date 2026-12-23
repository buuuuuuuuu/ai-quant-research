(() => {
  const root = document.querySelector("main.hc");
  const demo = root.dataset.demo === "1";
  const $ = id => document.getElementById("hc-" + id);
  const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
  const fmt = n => Number.isFinite(n) ? n.toFixed(2) : "—";
  const sfmt = n => Number.isFinite(n) ? (n > 0 ? "+" : "") + n.toFixed(2) : "—";

  let payload = null, range = 30, selectedDay = root.dataset.day || "", rev = 0;

  function linkUrl(path, day) {
    const q = new URLSearchParams();
    if (demo) q.set("demo", "true");
    if (day) q.set("day", day);
    const qs = q.toString();
    return qs ? `${path}?${qs}` : path;
  }

  function syncLinks(day) {
    if ($("back")) $("back").href = linkUrl("/market/heat", day);
    if ($("relay-link")) $("relay-link").href = linkUrl("/market/heat/relay", day);
    if ($("breadth-link")) $("breadth-link").href = linkUrl("/market/heat/breadth", day);
    if ($("quality-link")) $("quality-link").href = linkUrl("/market/heat/quality", day);
  }

  async function api(params={}) {
    const q = new URLSearchParams(params);
    if (demo) q.set("demo", "true");
    const res = await fetch("/api/v1/market-heat/cycle?" + q, {cache:"no-store"});
    if (res.status === 401) throw Error("登录已过期，请重新登录。");
    const json = await res.json();
    if (!res.ok) throw Error(json.detail || "读取失败");
    return json;
  }

  function renderDay(cur) {
    if (!cur) {
      $("kpis").innerHTML = '<div><span>当前阶段</span><strong>—</strong><small>暂无数据</small></div>';
      $("detail").innerHTML = '<p class="heat-note">暂无可用交易日记录。</p>';
      return;
    }
    selectedDay = cur.date;
    syncLinks(selectedDay);
    if ($("date").options.length) $("date").value = cur.date;
    const cards = [
      ["当前阶段", cur.display_label || cur.stage, cur.confirmed ? "已确认" : (cur.candidate_progress ? `候选 ${cur.candidate_progress}` : "预热/缺口")],
      ["连续天数", cur.stage === "观察中" ? "0 天" : `${cur.streak_days} 天`, "仅统计已确认段"],
      ["前一阶段", cur.prev_stage || "—", "最近一次切换前"],
      ["温度 H / 动量 D", `${fmt(cur.temp_h)} / ${sfmt(cur.momentum_d)}`, `当日 S = ${fmt(cur.score)}`],
    ];
    $("kpis").innerHTML = cards.map(([k, v, sub]) =>
      `<div><span>${esc(k)}</span><strong>${esc(v)}</strong><small>${esc(sub)}</small></div>`
    ).join("");

    $("day-badge").textContent = `${cur.date} · ${cur.rule_version}`;
    $("detail").innerHTML = `<dl>
      <div><dt>阶段状态</dt><dd><span class="hc-tag hc-stage-${esc(cur.stage)}">${esc(cur.display_label || cur.stage)}</span></dd></div>
      <div><dt>触发原因</dt><dd>${esc(cur.reason)}</dd></div>
      <div><dt>近 6 个连续交易日输入 S</dt><dd>${(cur.inputs || []).length ? (cur.inputs || []).map(v => v == null ? "缺" : fmt(v)).join(" → ") : "—"}</dd></div>
      <div><dt>缺失说明</dt><dd>${esc(cur.missing_reason || "无")}</dd></div>
    </dl>`;
  }

  function renderChartAndBand() {
    for (const b of $("range").children) b.setAttribute("aria-pressed", String(+b.dataset.range === range));
    const rows = (payload?.rows || []).slice(-range);
    if (!rows.length || !window.WorkbenchCharts) {
      $("chart").innerHTML = '<p class="heat-note">暂无可用温度序列。</p>';
      $("band").innerHTML = "";
      return;
    }
    window.WorkbenchCharts.draw(
      $("chart"), rows, "date",
      [
        {key:"temp_h", label:"温度 H（3日均）", color:"#dc394a", format:fmt},
        {key:"score", label:"赚钱效应 S", color:"#377aff", format:fmt},
      ],
      {title:"温度 H 与赚钱效应 S", axisFormatter:fmt, resetOnEscape:true, onSelect:d=>load(d)}
    );
    $("band").innerHTML = rows.map(r =>
      `<button type="button" class="hc-band-seg hc-stage-${esc(r.stage)}" data-pick="${esc(r.date)}" title="${esc(r.date)} · ${esc(r.display_label||r.stage)} (H=${fmt(r.temp_h)}, D=${sfmt(r.momentum_d)})" aria-label="${esc(r.date)} ${esc(r.stage)}"></button>`
    ).join("");
  }

  function renderMatrixAndRules(d) {
    const tr = d.transitions || {};
    $("ver").textContent = d.rule_version || "cycle-v1";
    $("trans-meta").textContent = tr.total_pairs
      ? `统计截止 ${d.cutoff || tr.end_date} · ${tr.start_date} ~ ${tr.end_date} · 共 ${tr.total_pairs} 对`
      : `统计截止 ${d.cutoff || "—"} · 暂无有效相邻已确认对`;
    $("trans-note").textContent = tr.note || "";
    const stages = d.stages || [];
    const header = `<tr><th>来源 \\ 次日</th>${stages.map(s => `<th>${esc(s)}</th>`).join("")}<th>样本对数</th></tr>`;
    const body = (tr.rows || []).map(row =>
      `<tr><td><span class="hc-tag hc-stage-${esc(row.source)}">${esc(row.source)}</span></td>` +
      row.cells.map(c => `<td>${row.sufficient && c.rate != null ? `${c.count} (${c.rate.toFixed(1)}%)` : `${c.count}`}</td>`).join("") +
      `<td>${row.total_pairs}${row.sufficient ? "" : "（不足20仅显次数）"}</td></tr>`
    ).join("");
    $("matrix").innerHTML = `<table><thead>${header}</thead><tbody>${body}</tbody></table>`;

    $("rules").innerHTML = `<table><thead><tr><th>顺序</th><th>候选阶段</th><th>触发条件</th><th>确认方式</th></tr></thead><tbody>` +
      (d.rules || []).map(r => `<tr><td>${r.order}</td><td>${esc(r.stage)}</td><td>${esc(r.condition)}</td><td>${esc(r.confirm)}</td></tr>`).join("") +
      `</tbody></table>`;

    const ev = d.evidence || {};
    if ($("ev-date")) $("ev-date").textContent = ev.date ? `截至 ${ev.date} · 仅供参考` : "仅供参考";
    const relayText = ev.one_to_two_rate != null
      ? `一进二 ${ev.one_to_two_rate.toFixed(1)}% (${ev.one_to_two_num}/${ev.one_to_two_den})${ev.max_height != null ? ` · 最高 ${ev.max_height} 板` : ""} · ${ev.relay_note || ""}`
      : (ev.relay_note || "请前往短线接力页核对");
    const breadthText = ev.ma20_rate != null
      ? `站上 MA20 ${ev.ma20_rate.toFixed(1)}% (${ev.ma20_num}/${ev.ma20_den})${ev.median_change != null ? ` · 中位 ${sfmt(ev.median_change)}%` : ""} · 不参与温度 H 加权`
      : (ev.breadth_note || "请前往市场广度页核对");
    const opinionText = ev.opinion_channels_ready > 0
      ? `已就绪 ${ev.opinion_channels_ready}/${ev.opinion_channels_total || 3} 渠道 · ${ev.opinion_note || ""}`
      : (ev.opinion_note || "独立留存，不参与温度 H 加权");
    $("evidence").innerHTML = `<dl>
      <div><dt>短线接力（一进二）</dt><dd>${esc(relayText)}</dd></div>
      <div><dt>市场广度（MA20 占比）</dt><dd>${esc(breadthText)}</dd></div>
      <div><dt>舆情与关注度</dt><dd>${esc(opinionText)}</dd></div>
    </dl>`;
  }

  async function load(targetDay="") {
    const ticket = ++rev;
    $("error").textContent = "";
    $("status").textContent = "读取情绪周期…";
    try {
      const res = await api(targetDay ? {day: targetDay} : {});
      if (ticket !== rev) return;
      payload = res;
      $("status").textContent = "";
      $("note").hidden = !res.note;
      $("note").textContent = res.note || "";
      const dates = res.dates?.length ? res.dates : (res.rows || []).map(r => r.date);
      if (dates.length) {
        $("date").hidden = false;
        $("date").replaceChildren(...dates.slice().reverse().map(d => new Option(d, d)));
        $("date").value = res.cutoff || res.current?.date || dates[dates.length - 1];
      } else {
        $("date").hidden = true;
      }
      renderChartAndBand();
      renderMatrixAndRules(res);
      renderDay(res.current);
    } catch (e) {
      if (ticket === rev) {
        $("status").textContent = "";
        $("error").textContent = e.message;
      }
    }
  }

  $("date").onchange = () => load($("date").value);
  $("band").onclick = e => {
    const b = e.target.closest("[data-pick]");
    if (b) load(b.dataset.pick);
  };
  $("range").onclick = e => {
    const b = e.target.closest("[data-range]");
    if (b && payload) { range = +b.dataset.range; renderChartAndBand(); }
  };
  load(selectedDay);
})();
