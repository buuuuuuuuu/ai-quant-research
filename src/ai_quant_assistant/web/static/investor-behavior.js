(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const demo = document.querySelector(".behavior").dataset.demo === "1";
  const charts = window.WorkbenchCharts;
  const fmt = v => Number.isFinite(v) ? v.toFixed(2) : "—";
  const stamp = iso => iso.slice(0,19).replace("T"," ");
  const colors = {new:"#3879f7", loyal:"#13a489", activity:"#e99733", split:"#9064e8"};
  const names = {new:"新晋关注", loyal:"铁杆关注", activity:"散户热情", split:"多空分歧"};
  const api = "/api/v1/market-heat/";
  const fanUrl = api + "investor-sources/fans";
  const dayMs = 86400000;
  const isoDate = time => new Date(time).toISOString().slice(0,10);
  let fanRows = [], marketRows = [], fanTicket = 0, marketTicket = 0, marketChart;
  const period = id => Number($(id+"-period").querySelector('[aria-pressed=true]').dataset.days);

  function append(parent, tag, content) {
    const node = document.createElement(tag);
    node.textContent = content;
    parent.append(node);
    return node;
  }

  async function fetchRecord(url, init = {}) {
    const response = await fetch(url, {cache:"no-store", ...init});
    if (response.status === 401) throw Error("登录已过期，请重新登录。");
    if (!response.headers.get("content-type")?.includes("json")) throw Error("未收到有效结果，请刷新页面。");
    const record = await response.json();
    if (!response.ok) throw Error(typeof record.detail === "string" ? record.detail : "请求失败，请检查输入。");
    return record;
  }

  // A change in the pane width should keep the chosen time span in view.
  // Observe width only so pointer zoom and the changing height of readouts stay independent.
  const plotted = new WeakMap();
  const resize = typeof ResizeObserver === "function" ? new ResizeObserver(entries => {
    for (const {target, contentRect} of entries) {
      const current = plotted.get(target);
      if (!current || !contentRect.width || current.width === contentRect.width) continue;
      current.width = contentRect.width;
      requestAnimationFrame(() => {
        if (plotted.get(target) === current) current.chart?.timeScale?.fitContent();
      });
    }
  }) : null;
  function clearPlot(host) {
    resize?.unobserve(host);
    plotted.delete(host);
    charts.clear(host);
  }

  function plot(id, rows, keys, title, select) {
    const host = $(id+"-chart");
    clearPlot(host);
    if (!rows.some(row => keys.some(key => Number.isFinite(row[key])))) {
      host.textContent = id === "topic" ? "所选区间没有可绘制的话题分数。" : "当前区间暂无可绘制的分数，可在下方查看采样情况。";
      return;
    }
    const format = v => fmt(v) + (id === "fan" ? "%" : "");
    const lines = keys.map(key => ({key, label:names[key], color:colors[key], format}));
    const chart = charts.draw(host, rows, "date", lines, {title, axisFormatter:format, onSelect:select, resetOnEscape:true});
    plotted.set(host, {chart, width:host.getBoundingClientRect().width});
    resize?.observe(host);
    return chart;
  }

  function showFans(day) {
    const index = fanRows.findIndex(r => r.date === day);
    $("fan-day").textContent = day + (index < 0 ? " · 无样本" : " " + fanRows[index].time + " · 粉丝占比");
    for (const key of ["new","loyal"]) {
      $(key+"-score").textContent = index < 0 ? "—" : fmt(fanRows[index][key]) + "%";
      const delta = index > 0 ? fanRows[index][key] - fanRows[index-1][key] : null;
      $(key+"-delta").textContent = delta === null ? "" : "较上次 " + (delta > 0 ? "+" : "") + fmt(delta) + " 个百分点";
    }
  }

  function drawFans() {
    if (!fanRows.length) return;
    const latest = fanRows.at(-1).date;
    const days = period("fan");
    const start = days === 366 ? -Infinity : Date.parse(latest) - (days - 1)*dayMs;
    const rows = [];
    // Mark gaps without allocating every intervening date in a sparse archive.
    for (const sample of fanRows) {
      const stamp = Date.parse(sample.date);
      if (stamp < start) continue;
      if (rows.length) {
        const next = Date.parse(rows.at(-1).date) + dayMs;
        if (next < stamp) rows.push({date:isoDate(next)});
      }
      rows.push(sample);
    }
    $("fan-data").hidden = false;
    showFans(latest);
    plot("fan", rows, ["new","loyal"], "新晋与铁杆关注占比走势", showFans);
  }

  function sampleFans() {
    return Array.from({length:180}, (_,i) => {
      const fresh = Number((36 + 9*Math.sin(i/9) + 4*Math.sin(i/2) + 2*Math.cos(i*4)).toFixed(2));
      return {date:isoDate(Date.UTC(2026,11,18)-(179-i)*dayMs), time:"23:00:00", new:fresh, loyal:100-fresh};
    });
  }

  async function loadFans(refresh = false) {
    const input = $("fan-code");
    const code = input.value;
    const ticket = ++fanTicket;
    const state = $("fan-state");
    fanRows = [];
    $("fan-data").hidden = true;
    clearPlot($("fan-chart"));
    if (!input.validity.valid) {
      state.textContent = "请输入以 00、30、60 或 68 开头的六位股票代码。";
      return;
    }
    if (demo) {
      state.textContent = "模拟样本 · 180 天";
      fanRows = sampleFans();
      drawFans();
      return;
    }
    if (refresh) input.disabled = $("fan-refresh").disabled = true;
    state.textContent = refresh ? "正在读取东方财富粉丝结构…" : "正在读取本地记录…";
    try {
      const result = refresh
        ? await fetchRecord(fanUrl, {method:"POST", headers:{"Content-Type":"application/json"},body:JSON.stringify({code,confirm:true})})
        : await fetchRecord(fanUrl+"?code="+encodeURIComponent(code));
      if (ticket !== fanTicket) return;
      if (result.code !== code || result.source !== "fans") throw Error("返回代码不匹配。");
      const sample = result.status === "ready" ? result : result.last_success;
      const note = result.message ? result.message + "。" : "";
      if (!sample?.data?.history?.length) {
        state.textContent = note + (sample ? "旧记录只有均值，点击「更新关注」获取逐日占比。" : "暂无逐日记录，点击「更新关注」获取数据。");
        return;
      }
      fanRows = sample.data.history;
      state.textContent = note + (sample === result ? "采集于 " : "显示上次成功记录 · ") +
        stamp(sample.checked) + " · " + fanRows.length + " 个有效日期";
      drawFans();
    } catch (e) {
      if (ticket === fanTicket) state.textContent = "无法读取关注记录。" + e.message;
    } finally {
      if (refresh) input.disabled = $("fan-refresh").disabled = false;
    }
  }

  const topicButtons = [...$("topic-cards").querySelectorAll("button")];
  const topicColors = {family:"#c05f9e", novice:"#3976f3", veteran:"#0caa89", frenzy:"#df7623", panic:"#9064e8"};
  const topicKeys = topicButtons.map(b => b.dataset.topic);
  let topicChart;
  for (const button of topicButtons) {
    const key = button.dataset.topic;
    names[key] = button.dataset.name;
    colors[key] = topicColors[key];
    button.style.setProperty("--topic", colors[key]);
  }

  function showTopics(row) {
    const topic = row.topics;
    const signed = n => (n > 0 ? "+" : "") + fmt(n);
    const sample = [row.date, $("channel").selectedOptions[0].textContent, demo ? "模拟股吧" : "东方财富股吧"];
    if (topic.observed) sample.push(stamp(topic.observed).slice(11));
    if (topic.titles != null) sample.push(topic.titles+" 条标题",topic.bars+" / "+topic.target+" 个股吧有帖");
    if (topic.method) sample.push(topic.method);
    if (topic.retained) sample.push("更新失败，沿用同日上次记录");
    if (topic.coverage) sample.push("样本量"+topic.coverage);
    if (topic.reason) sample.push(topic.reason);
    if (!demo && topic.reason && topic.titles == null) {
      sample.push($("channel").value === "live" ? "请在更新舆情时勾选股吧抽样" : "请在收盘采集时勾选股吧抽样");
    }
    $("topic-state").textContent = sample.join(" · ");
    for (const button of topicButtons) {
      const key = button.dataset.topic;
      button.querySelector("strong").textContent = fmt(topic.scores?.[key]);
      button.querySelector(".hits").textContent = topic.hits ? "命中 "+topic.hits[key]+" / "+topic.titles : "无有效样本";
      button.querySelector(".delta").textContent = topic.delta ? "较均分 "+signed(topic.delta[key]) : "";
    }
    $("base-info").textContent = topic.groups ?
      topic.since+" 至 "+topic.until+" · 对比前五次均分，反向变化各达 1 分时标记。" :
      topic.scores ? "前五次快照中有 "+topic.comparable+" 次有效，满 5 次可判断。" : "当次样本不足，暂不判断。";
    for (const [pair,keys] of [["experience",["novice","veteran"]],["emotion",["frenzy","panic"]]]) {
      const article = $("signal-"+pair);
      article.querySelector("strong").textContent = topic.groups?.[pair] ?? "待积累";
      article.querySelector("p").textContent = topic.groups ?
        keys.map(key => names[key]+" "+fmt(topic.baseline[key])+" → "+fmt(topic.scores[key])).join("　") : "";
    }
  }

  function drawTopics() {
    const rows = marketRows.slice(-period("market"));
    const keys = topicButtons.filter(b => b.getAttribute("aria-pressed") === "true").map(b => b.dataset.topic);
    for (const preset of $("comparisons").children) {
      preset.setAttribute("aria-pressed", String(preset.dataset.show === "all" ? keys.length === topicKeys.length :
        preset.dataset.show === keys.join(",")));
    }
    for (const button of topicButtons) {
      button.disabled = keys.length === 1 && button.dataset.topic === keys[0];
    }
    topicChart = plot("topic", rows.map(r => ({date:r.date, ...r.topics.scores})),
      keys, "股吧五类话题指数对比", day => {showMarket(day); marketChart?.select(day);});
    if ($("market-day").value !== rows.at(-1).date) topicChart?.select($("market-day").value);
  }

  $("comparisons").onclick = event => {
    const choice = event.target.closest("button")?.dataset.show;
    if (!choice) return;
    for (const b of topicButtons) b.setAttribute("aria-pressed", String(choice === "all" || choice.split(",").includes(b.dataset.topic)));
    drawTopics();
  };
  for (const button of topicButtons) {
    button.onclick = () => {
      button.setAttribute("aria-pressed", String(button.getAttribute("aria-pressed") !== "true"));
      drawTopics();
    };
  }

  function showMarket(day) {
    const row = marketRows.find(r => r.date === day);
    if (!row) return;
    $("market-day").value = day;
    showTopics(row);
    $("market-warning").textContent = row.warnings.join(" · ");
    $("parts").replaceChildren();
    for (const key of ["activity","split"]) {
      const {score,weight,parts} = row[key];
      $(key+"-score").textContent = fmt(score);
      $(key+"-info").textContent = "有效权重 " + weight + "% · " + (score == null ?
        (key === "activity" ? "未达 60%，详见明细" : "缺少有效多空样本") :
        (key === "activity" ? "高分表示近期参与更活跃" : "高分表示双方更接近"));
      const group = append($("parts"),"article","");
      append(group,"h3",names[key]+" · "+day);
      for (const part of parts) {
        const section = append(group,"div","");
        section.className = "metric";
        append(section,"h4",part.name);
        append(section,"p",part.evidence + (part.observed ? " · "+part.observed.slice(11,16) : ""));
        const dl = append(section,"dl","");
        for (const [name, value] of [["原始分",fmt(part.raw)],["权重",part.weight+"%"],["贡献",fmt(part.points)]]) {
          const block = append(dl,"div","");
          append(block,"dt",name);
          append(block,"dd",value);
        }
        if (part.reason) append(section,"p",part.reason);
      }
    }
  }

  function drawMarket() {
    if (!marketRows.length) return;
    const rows = marketRows.slice(-period("market"));
    $("market-data").hidden = false;
    $("market-day").replaceChildren(...rows.slice().reverse().map(r => new Option(r.date,r.date)));
    showMarket(rows.at(-1).date);
    drawTopics();
    marketChart = plot("market", rows.map(r => ({date:r.date, activity:r.activity.score, split:r.split.score})),
      ["activity","split"], "市场热情和多空分歧走势", day => {showMarket(day); topicChart?.select(day);});
  }

  async function loadMarket(mode) {
    const ticket = ++marketTicket;
    marketRows = [];
    clearPlot($("market-chart"));
    clearPlot($("topic-chart"));
    marketChart = topicChart = null;
    $("topic-empty").hidden = $("market-data").hidden = true;
    const state = $("market-state");
    state.textContent = "正在读取舆情记录…";
    try {
      const result = await fetchRecord(api+"behavior?mode="+mode+(demo ? "&demo=true" : ""));
      if (ticket !== marketTicket) return;
      $("channel").value = result.mode;
      marketRows = result.rows;
      $("topic-empty").hidden = marketRows.length > 0;
      state.textContent = marketRows.length ? "最近记录 " + marketRows.at(-1).date + " · 可查看 " + marketRows.length + " 次快照" :
        result.mode === "live" ? "暂无独立舆情。点击「更新舆情」，勾选百度投票、股吧抽样和雪球讨论并确认。" :
          "尚无收盘快照。可以切换至独立舆情，或在收盘后更新市场热度。";
      drawMarket();
    } catch(e) {
      if (ticket === marketTicket) state.textContent = "读取失败。" + e.message;
    }
  }

  $("fan-form").onsubmit = e => {
    e.preventDefault();
    if (demo || $("fan-code").disabled) return;
    if (confirm("确认联网读取东方财富 " + $("fan-code").value + " 的粉丝结构并保存本地记录？")) loadFans(true);
  };
  $("fan-code").oninput = () => loadFans();
  $("channel").onchange = () => loadMarket($("channel").value);
  $("market-day").onchange = () => {
    showMarket($("market-day").value);
    marketChart?.select($("market-day").value);
    topicChart?.select($("market-day").value);
  };
  for (const id of ["market","fan"]) {
    $(id+"-period").onclick = event => {
      const choice = event.target.closest("button");
      if (!choice) return;
      for (const b of choice.parentNode.children) b.setAttribute("aria-pressed", String(b === choice));
      if (id === "market") drawMarket(); else drawFans();
    };
  }
  loadFans();
  const mode = new URLSearchParams(location.search).get("mode");
  loadMarket(["live","close"].includes(mode) ? mode : "auto");
})();
