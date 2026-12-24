(() => {
  const root = document.querySelector("main.hr");
  const demo = root.dataset.demo === "1";
  const $ = id => document.getElementById("hr-" + id);
  const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
  const fmt = n => Number.isFinite(n) ? n.toFixed(1) : "—";
  const pct = n => Number.isFinite(n) ? (n > 0 ? "+" : "") + n.toFixed(2) + "%" : "—";
  const money = n => !Number.isFinite(n) ? "—" : n >= 1e8 ? (n / 1e8).toFixed(2) + " 亿" : (n / 1e4).toFixed(0) + " 万";
  const pp = (cur, prev) => {
    if (!Number.isFinite(cur) || !Number.isFinite(prev)) return "较昨日 —";
    const diff = cur - prev;
    if (diff === 0) return "较昨日 0.0 个百分点";
    return `较昨日${diff > 0 ? "上升" : "下降"} ${Math.abs(diff).toFixed(1)} 个百分点`;
  };
  const tone = n => n > 0 ? "up" : n < 0 ? "down" : "";
  const PAGE_SIZE = 30;

  let payload = null, range = 30, fateFilter = "", rungFilter = null, rev = 0;
  let fateShown = PAGE_SIZE;
  const expandedRungs = new Set();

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

  async function api(params={}) {
    const q = new URLSearchParams(params);
    if (demo) q.set("demo", "true");
    const res = await fetch("/api/v1/market-heat/relay?" + q, {cache:"no-store"});
    if (res.status === 401) throw Error("登录已过期，请重新登录。");
    const json = await res.json();
    if (!res.ok) throw Error(json.detail || "读取失败");
    return json;
  }

  function renderKpis(d, prevPoint) {
    const p = d.promotions || {};
    const yzt = d.yesterday_zt_summary || {};
    const yztSub = yzt.discrepancy_note
      ? `可比 ${yzt.comparable_valid_count} 家均值 ${pct(yzt.comparable_mean)}（原始 ${yzt.raw_valid_count} 家 ${pct(yzt.raw_mean)}）`
      : (yzt.reason || pp(yzt.median, prevPoint?.yzt_median));
    const cards = [
      ["一进二", p.one_to_two?.rate != null ? fmt(p.one_to_two.rate) + "%" : "—",
        p.one_to_two?.denominator != null ? `${p.one_to_two.numerator}/${p.one_to_two.denominator}` : "不可计算",
        p.one_to_two?.reason || pp(p.one_to_two?.rate, prevPoint?.one_to_two)],
      ["二进三", p.two_to_three?.rate != null ? fmt(p.two_to_three.rate) + "%" : "—",
        p.two_to_three?.denominator != null ? `${p.two_to_three.numerator}/${p.two_to_three.denominator}` : "不可计算",
        p.two_to_three?.reason || pp(p.two_to_three?.rate, prevPoint?.two_to_three)],
      ["高位晋级（3板+）", p.high_promotion?.rate != null ? fmt(p.high_promotion.rate) + "%" : "—",
        p.high_promotion?.denominator != null ? `${p.high_promotion.numerator}/${p.high_promotion.denominator}` : "不可计算",
        p.high_promotion?.reason || pp(p.high_promotion?.rate, prevPoint?.high_promotion)],
      ["昨日涨停收益中位数", yzt.median != null ? pct(yzt.median) : "—",
        yzt.valid_count != null ? `有效 ${yzt.valid_count}/${yzt.target_count}` : "缺失",
        yztSub],
    ];
    $("kpis").innerHTML = cards.map(([k, v, frac, sub]) =>
      `<div><span>${esc(k)}</span><strong>${esc(v)}</strong><small>${esc(frac)} · ${esc(sub)}</small></div>`
    ).join("");
  }

  function renderConflicts(d) {
    const items = d.conflict_evidence || [];
    const anomalies = d.anomaly_evidence || [];
    $("conflicts-card").hidden = !items.length && !anomalies.length;
    if (!items.length && !anomalies.length) return;
    const total = items.length + anomalies.length;
    $("conflicts-count").textContent = `${total} 条证据`;
    const rows = [
      ...items.map(c => `<tr><td>${esc(c.day)}</td><td>${esc(c.name)} <small class="heat-muted">${esc(c.code)}</small></td><td>跨池冲突：${esc((c.flags||[]).join("、"))}</td></tr>`),
      ...anomalies.map(a => `<tr><td>${esc(a.day)}</td><td>${esc(a.name)} <small class="heat-muted">${esc(a.code)}</small></td><td>结转异常：${esc((a.flags||[]).join("、"))}${a.today_change != null ? `（今日 ${pct(a.today_change)}）` : ""}</td></tr>`),
    ];
    $("conflicts").innerHTML = `<table><thead><tr><th>日期</th><th>股票</th><th>冲突 / 异常证据</th></tr></thead><tbody>` +
      rows.join("") + `</tbody></table>`;
  }

  function renderLadder(d) {
    $("height-badge").textContent = d.max_height != null ? `最高 ${d.max_height} 板` : "缺失";
    if (!d.ladder?.length) {
      $("ladder").innerHTML = '<p class="heat-note">当日无涨停池记录或涨停数为 0。</p>';
      return;
    }
    $("ladder").innerHTML = d.ladder.map(rung => {
      if (rung.gap) {
        return `<div class="hr-rung gap"><div class="hr-rung-head"><strong>${esc(rung.label)}</strong><span>断层（0 只）</span></div></div>`;
      }
      const open = expandedRungs.has(rung.height);
      const shown = open ? rung.stocks : rung.stocks.slice(0, 12);
      const chips = shown.map(s =>
        `<span class="hr-chip${s.tag==="晋级"?" up":""}" title="${esc(s.code)} ${esc(s.tag)}">${esc(s.name)} ${esc(s.fbt ? s.fbt.slice(0,5) : "")}${s.tag==="口径冲突"?" ⚠":""}</span>`
      ).join("") + (!open && rung.stocks.length > 12 ? `<button type="button" class="hr-chip hr-more-btn" data-expand-rung="${rung.height}">展开剩余 ${rung.stocks.length - 12} 只</button>` : "");
      return `<div class="hr-rung"><div class="hr-rung-head"><button type="button" class="hr-rung-btn" data-rung="${rung.height}" aria-pressed="${rungFilter===rung.height}">${esc(rung.label)} · ${rung.count} 只</button><span class="heat-muted">${rung.height===1?"首板/新进":"连板"}</span></div><div class="hr-chips">${chips}</div></div>`;
    }).join("");
  }

  function renderFates(d) {
    const fc = d.fate_counts || {};
    $("fate-badge").textContent = d.prev_date ? `对比基准日 ${d.prev_date}` : "无上一交易日";
    const labels = [["", "全部"], ["继续涨停", `继续涨停 ${fc.promoted||0}`], ["炸板未封", `炸板 ${fc.broken||0}`], ["跌停", `跌停 ${fc.limit_down||0}`], ["其他正常交易", `其他 ${fc.normal||0}`], ["停牌", `停牌 ${fc.suspended||0}`], ["未知", `未知 ${fc.unknown||0}`], ["口径冲突", `冲突 ${fc.conflict||0}`]];
    $("fate-pills").innerHTML = labels.map(([k, txt]) =>
      `<button type="button" class="hr-fate-pill" data-fate="${esc(k)}" aria-pressed="${fateFilter===k}">${esc(txt)}</button>`
    ).join("");
    let rows = d.fates || [];
    if (fateFilter) rows = rows.filter(r => r.fate === fateFilter);
    if (rungFilter != null) rows = rows.filter(r => r.prev_lbc === rungFilter);
    if (!rows.length) {
      $("fates").innerHTML = '<p class="heat-note">当前筛选条件下无记录。</p>';
      $("fates-pager").innerHTML = "";
      return;
    }
    const visible = rows.slice(0, fateShown);
    $("fates").innerHTML = `<table><thead><tr><th>股票</th><th>昨板</th><th>今日去向</th><th>今日涨跌</th></tr></thead><tbody>` +
      visible.map(r => `<tr><td>${esc(r.name)} <small class="heat-muted">${esc(r.code)}</small></td><td>${r.prev_lbc}板</td><td>${esc(r.fate)}${r.conflict?" ⚠":""}</td><td class="${tone(r.change)}">${pct(r.change)}</td></tr>`).join("") +
      `</tbody></table>`;
    $("fates-pager").innerHTML = rows.length > visible.length
      ? `<span class="heat-muted">已显示 ${visible.length}/${rows.length} 条</span> <button type="button" data-more="page">加载更多</button> <button type="button" data-more="all">展开全部</button>`
      : `<span class="heat-muted">已全部显示（共 ${rows.length} 条）</span>`;
  }

  function renderGroups(d) {
    const dtc = d.limit_down_continuation || {};
    $("dt-cont").textContent = dtc.rate != null ? `跌停延续率 ${fmt(dtc.rate)}% (${dtc.numerator}/${dtc.denominator})` : "跌停延续率 —";
    $("groups").innerHTML = `<table><thead><tr><th>昨日分组</th><th>有效/目标</th><th>均值</th><th>中位数</th><th>严格上涨</th><th>跌至 −5%↓</th></tr></thead><tbody>` +
      (d.groups || []).map(g => `<tr>
        <td><strong>${esc(g.label)}</strong></td>
        <td>${g.valid_count ?? "—"}/${g.target_count ?? "—"}</td>
        <td class="${tone(g.mean)}">${g.mean != null ? pct(g.mean) : "—"}</td>
        <td class="${tone(g.median)}">${g.median != null ? pct(g.median) : "—"}</td>
        <td>${g.up_rate != null ? `${fmt(g.up_rate)}% (${g.up_count}/${g.valid_count})` : "—"}</td>
        <td>${g.down5_rate != null ? `${fmt(g.down5_rate)}% (${g.down5_count}/${g.valid_count})` : "—"}</td>
      </tr>`).join("") + `</tbody></table>`;
  }

  function renderSeal(d) {
    const sq = d.seal_quality || {};
    $("reseal").textContent = sq.reseal_rate != null ? `回封占比 ${fmt(sq.reseal_rate)}% (${sq.resealed_count}/${sq.known_open_count})` : "回封占比 —";
    const total = Math.max(1, sq.total_limit_up || 0);
    const slotHtml = (sq.seal_slots || []).map(s =>
      `<div class="hr-seal-row"><span>${esc(s.slot)}</span><div class="hr-seal-track"><div class="hr-seal-fill" style="width:${(100*s.count/total).toFixed(1)}%"></div></div><span>${s.count}</span></div>`
    ).join("");
    const openHtml = (sq.open_buckets || []).map(b =>
      `<div class="hr-seal-row"><span>开板 ${esc(b.bucket)}</span><div class="hr-seal-track"><div class="hr-seal-fill" style="width:${(100*b.count/total).toFixed(1)}%"></div></div><span>${b.count}</span></div>`
    ).join("");
    $("seal").innerHTML = `<div class="hr-seal-bars"><strong>首封时段分布</strong>${slotHtml || '<p class="heat-note">暂无记录</p>'}</div>
      <div class="hr-seal-bars"><strong>开板次数分布</strong>${openHtml || '<p class="heat-note">暂无记录</p>'}</div>
      <p class="heat-note">封单金额（单位：元，与成交额分开）：有效 ${sq.seal_amount_count ?? 0} 只 · 中位数 ${money(sq.seal_amount_median)} · 合计 ${money(sq.seal_amount_sum)}</p>`;
  }

  function drawChart(series) {
    for (const b of $("range").children) b.setAttribute("aria-pressed", String(+b.dataset.range === range));
    const rows = (series || []).slice(-range);
    if (!rows.length || !window.WorkbenchCharts) {
      $("chart").innerHTML = '<p class="heat-note">暂无足够的接力历史序列。</p>';
      return;
    }
    window.WorkbenchCharts.draw(
      $("chart"), rows, "date",
      [
        {key:"one_to_two", label:"一进二 %", color:"#dc394a", format:fmt},
        {key:"two_to_three", label:"二进三 %", color:"#377aff", format:fmt},
      ],
      {title:"短线晋级率 %", axisFormatter:v=>fmt(v)+"%", resetOnEscape:true, onSelect:day=>load(day)}
    );
  }

  async function load(day="") {
    const ticket = ++rev;
    $("error").textContent = "";
    $("status").textContent = "读取接力数据…";
    try {
      const res = await api(day ? {day, days:90} : {days:90});
      if (ticket !== rev) return;
      payload = res;
      fateShown = PAGE_SIZE;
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
      $("note").hidden = !res.note;
      $("note").textContent = res.note || "";
      renderKpis(res, prevPt);
      renderConflicts(res);
      renderLadder(res);
      renderFates(res);
      renderGroups(res);
      renderSeal(res);
      drawChart(res.history);
    } catch (e) {
      if (ticket === rev) {
        $("status").textContent = "";
        $("error").textContent = e.message;
      }
    }
  }

  $("date").onchange = () => { rungFilter = null; fateFilter = ""; expandedRungs.clear(); load($("date").value); };
  $("range").onclick = e => {
    const b = e.target.closest("[data-range]");
    if (b && payload) { range = +b.dataset.range; drawChart(payload.history); }
  };
  $("ladder").onclick = e => {
    const exp = e.target.closest("[data-expand-rung]");
    if (exp && payload) {
      expandedRungs.add(+exp.dataset.expandRung);
      renderLadder(payload);
      return;
    }
    const b = e.target.closest("[data-rung]");
    if (b && payload) {
      const h = +b.dataset.rung;
      rungFilter = rungFilter === h ? null : h;
      fateShown = PAGE_SIZE;
      renderLadder(payload);
      renderFates(payload);
    }
  };
  $("fate-pills").onclick = e => {
    const b = e.target.closest("[data-fate]");
    if (b && payload) {
      fateFilter = b.dataset.fate;
      fateShown = PAGE_SIZE;
      renderFates(payload);
    }
  };
  $("fates-pager").onclick = e => {
    const b = e.target.closest("[data-more]");
    if (!b || !payload) return;
    if (b.dataset.more === "all") fateShown = (payload.fates || []).length;
    else fateShown += PAGE_SIZE;
    renderFates(payload);
  };
  load(root.dataset.day || "");
})();
