// The landing page only reads published local snapshots. No sync on navigation.
(() => {
  const byId = id => document.getElementById(id);
  const escape = text => String(text ?? "—").replace(/[&<>"']/g,
    c => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[c]);
  const format = new Intl.NumberFormat("zh-CN", {minimumFractionDigits:2, maximumFractionDigits:2});
  const price = n => Number.isFinite(n) ? format.format(n) : "—";
  const tone = n => n > 0 ? "rise" : n < 0 ? "fall" : "";
  const signed = n => (n > 0 ? "+" : "") + price(n);
  const pct = n => Number.isFinite(n) ? signed(100*n) + "%" : "—";
  const state = key => { try { return localStorage.getItem("zt."+key); } catch { return null; } };
  const save = (key, value) => { try { localStorage.setItem("zt."+key,value); } catch {} };
  const get = async path => {
    const response = await fetch("/api/v1/terminal/" + path);
    if (!response.ok) throw Error();
    return response.json();
  };
  const empty = (msg, url, action) => `<div class="zt-empty">${msg}<a href="${url}">${action} →</a></div>`;

  // Tiny, non-interactive previews. Missing observations split the stroke.
  function spark(values, id) {
    const clean = values.filter(Number.isFinite);
    if (clean.length < 2) return "";
    const min = Math.min(...clean), span = Math.max(...clean) - min;
    let path = "";
    values.forEach((n,i) => {
      if (!Number.isFinite(n)) return;
      path += (Number.isFinite(values[i-1]) ? "L":"M") +
        (i*100/(values.length-1)).toFixed(2) + " " + (span ? 33-30*(n-min)/span : 18).toFixed(2);
    });
    return `<svg class="zt-spark" viewBox="0 0 100 36" aria-hidden="true" preserveAspectRatio="none">
      <defs><linearGradient id="${id}" x2="0" y2="1"><stop stop-color="currentColor" stop-opacity=".2"/><stop offset="1" stop-color="currentColor" stop-opacity="0"/></linearGradient></defs>
      ${clean.length === values.length ? `<path d="${path} L100 36H0Z" fill="url(#${id})"/>` : ""}
      <path d="${path}" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>`;
  }

  const selector = byId("zt-instrument"), chart = byId("zt-chart");
  const periods = [...byId("zt-periods").children];
  let days = periods.find(b => b.dataset.days === state("days"))?.dataset.days || "30";
  function summary({series}) {
    const last = series.at(-1), prev = series.at(-2)?.close;
    const change = last?.close != null && prev > 0 ? last.close-prev : null;
    return {value:price(last?.close), date:last?.date, change,
            rate:change == null ? null : change/prev};
  }
  function showMarket({quotes, stocks}) {
    const strip = byId("zt-quotes");
    strip.innerHTML = quotes.map((q,i) => {
      const s = summary(q);
      selector.add(new Option(q.name, q.symbol));
      return `<button type="button" data-symbol="${escape(q.symbol)}"><span>
        <b>${escape(q.name)}</b><strong>${s.date ? s.value : "暂无数据"}</strong>
        <small class="${tone(s.rate)}">${pct(s.rate)} <time>${escape(s.date)}</time></small></span>
        <span class="${tone(s.rate)}">${spark(q.series.slice(-30).map(r=>r.close),"q"+i)}</span></button>`;
    }).join("");
    byId("zt-stocks").innerHTML = stocks.length ? `<div class="zt-stock"><span>名称</span><span>未复权收盘</span><span>较上条</span></div>` + stocks.map(q => {
      const s = summary(q);
      return `<a class="zt-stock" href="/stocks/${encodeURIComponent(q.symbol)}"><span>${escape(q.name)}<small>${escape(q.symbol)}</small></span>
        <span>${s.value}<small>${escape(s.date)}</small></span><span class="${tone(s.rate)}">${pct(s.rate)}</span></a>`;
    }).join("") : empty("默认股票池还没有股票","/data/pools","管理股票池");
    function draw() {
      const q = quotes.find(item=>item.symbol===selector.value);
      const gold = q.symbol === "Au99.99";
      for (const b of strip.children) b.setAttribute("aria-pressed",String(b.dataset.symbol === q.symbol));
      for (const b of periods) b.setAttribute("aria-pressed",String(b.dataset.days===days));
      const s = summary(q);
      byId("zt-price").innerHTML = `<strong>${s.value}</strong><b class="${tone(s.rate)}">${signed(s.change)}　${pct(s.rate)}</b><small>${escape(s.date)} · ${gold?"元/克":"点"} · 较上一条记录</small>`;
      const start = days==="all" ? -Infinity : Date.parse(s.date)-(Number(days)-1)*86400000;
      const rows = q.series.filter(row=>Date.parse(row.date)>=start);
      if (!rows.some(row=>Number.isFinite(row.close))) {
        window.WorkbenchCharts.clear(chart);
        chart.innerHTML = empty("该区间没有本地收盘数据", gold?"/market/gold":"/data?dataset=benchmarks", gold?"查看黄金行情":"查看指数数据");
        return;
      }
      window.WorkbenchCharts.draw(chart,rows,"date",[{key:"close",label:q.name,color:"#3375ff",area:true,format:price}],
        {title:q.name+"收盘走势",axisFormatter:price});
    }
    selector.value = (quotes.find(q=>q.symbol===state("instrument")) || quotes.find(q=>q.series.length) || quotes[0]).symbol;
    selector.onchange = () => { save("instrument",selector.value); draw(); };
    for (const b of strip.children) b.onclick = () => { selector.value=b.dataset.symbol; selector.onchange(); };
    for (const b of periods) b.onclick = () => { days=b.dataset.days; save("days",days); draw(); };
    draw();
  }
  const expand = byId("zt-expand");
  function zoom(open) {
    byId("zt-trend").classList.toggle("expanded",open);
    expand.textContent = open ? "×" : "⤢";
    expand.title = open ? "收起图表" : "展开图表";
    expand.setAttribute("aria-label",expand.title);
    expand.setAttribute("aria-expanded",String(open));
  }
  expand.onclick = () => zoom(!byId("zt-trend").classList.contains("expanded"));
  document.addEventListener("keydown",e=>{ if(e.key==="Escape") zoom(false); });
  byId("zt-date").textContent = new Intl.DateTimeFormat("zh-CN",{
    timeZone:"Asia/Shanghai",year:"numeric",month:"long",day:"numeric",weekday:"long"
  }).format(new Date());
  get("market").then(showMarket).catch(()=>{
    byId("zt-quotes").textContent = "本地行情读取失败，请稍后刷新。";
    byId("zt-stocks").textContent = "暂时无法读取股票池";
    chart.innerHTML = empty("请核对数据状态","/data","数据管理");
  });
  const recent = byId("zt-recent");
  get("recent").then(rows=>{
    recent.innerHTML = rows.length ? `<div class="zt-run"><span>策略类型</span><span>回测区间</span><span>累计收益</span><span>最大回撤幅度</span><span>夏普比率</span><span>净值走势</span><span>操作</span></div>` +
      rows.map((r,i)=>`<a class="zt-run" href="${escape(r.detail_url)}" title="${escape(r.run_id)}">
      <span><svg width="20" height="18" viewBox="0 0 20 18" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M1 15l6-7 4 4 7-9m-6 0h6v6"/></svg>${escape(r.label)}</span>
      <span>${escape(r.start_date)} — ${escape(r.end_date)}</span><span class="${tone(r.total_return)}">${pct(r.total_return)}</span>
      <span>${Number.isFinite(r.max_drawdown)?price(Math.abs(r.max_drawdown)*100)+"%":"—"}</span><span>${price(r.sharpe_ratio)}</span>
      <span>${spark(r.curve || [],"r"+i)||"—"}</span><span>查看详情 ↗</span></a>`).join("")
      : empty("还没有已完成的组合回测","/backtests","新建回测");
  }).catch(()=>{ recent.innerHTML = empty("历史记录暂不可用","/backtests/history","查看历史"); });
})();
