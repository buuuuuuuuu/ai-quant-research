(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const form = $("study-form");
  const demo = document.querySelector(".study").dataset.demo === "1";
  const reasons = {
    ok: "有效", pending: "后续天数不足", missing_score: "缺少评分",
    calendar_missing: "日历未覆盖", calendar_gap: "日历不连续", missing_change: "缺少指数涨跌幅"
  };
  const fixed = n => n == null ? "—" : n.toFixed(2);
  const signed = n => (n > 0 ? "+" : "") + fixed(n);
  const pct = n => n == null ? "—" : signed(n) + "%";
  const rate = n => n == null ? "—" : fixed(n) + "%";
  const color = n => n > 0 ? "study-up" : n < 0 ? "study-down" : "";
  function element(tag, text, className = "") {
    const node = document.createElement(tag);
    node.textContent = text;
    node.className = className;
    return node;
  }

  const pairs = {experience:["小白","老鸟"], emotion:["狂热","恐慌"]};
  const isTopic = key => !["quadrant","money","attention"].includes(key);
  $("dimension").value = $("dimension").dataset.start || "money";
  let active, rows = [], page = 0;
  function coverage(data) {
    const {scored, verified, snapshots, minimum, status, start, end, calendar_end} = data;
    $("progress").textContent = '已核对交易日 ' + verified + (verified < minimum ? ' / ' + minimum : ' 天');
    const bar = document.querySelector(".coverage progress");
    bar.max = minimum;
    bar.value = Math.min(minimum, verified);
    $("range").textContent = (start ? start + " 至 " + end + "　·　" : "") +
      snapshots + " 份快照　·　" + scored + " 份有评分";
    $("guide").hidden = status === "ready";
    $("guide-link").hidden = demo;
    const pair = pairs[data.dimension];
    const topic = isTopic(data.dimension);
    $("topic-note").hidden = !topic;
    $("topic-note").textContent = pair ?
      "对比前五次收盘均分，两项反向变化且各达 1 分才计为背离。其余有效样本作为对照。" :
      "股吧标题命中占比按 1、3、5 分分组。名称只指话题，不代表发帖人身份。";
    $("first-field").textContent = pair ? pair[0]+"变化（分）" : topic ? "话题分" : "赚钱效应";
    $("second-field").textContent = pair ? pair[1]+"变化（分）" : topic ? "命中 / 标题" : "热情度";
    if (!demo) $("guide-link").href = "?demo=true&dimension="+data.dimension;
    if (status === "calendar_required") {
      $("guide-title").textContent = "需要补齐上交所交易日历";
      $("guide-note").textContent = "请在「系统管理」查看核心增量同步和交易日历覆盖情况。只统计能与日历匹配的收盘评分。";
    } else if (status === "collecting") {
      $("guide-title").textContent = "还需 " + (minimum - scored) + " 份有效评分";
      $("guide-note").textContent = (demo ? "请将截至日期调后。" :
        "请在交易日收盘后采集市场热度，或在系统管理中启用每日采集。") +
        (topic ? "只算收盘快照中完成的股吧抽样，请勾选「股吧抽样」。旧版快照无法补算，独立舆情不计入研究。" :
          "每个交易日只计一次。热情度需要先积累历史，四象限要求两项评分都有效。");
    }
    const notes = [];
    if (scored > verified) notes.push("有 " + (scored - verified) + " 份评分未匹配交易日历。");
    if (calendar_end && end > calendar_end) notes.push("本地交易日历仅到 " + calendar_end + "，请同步日历。");
    if (status === "ready" && !data.rows) notes.push("样本已就绪，点击「分析样本」查看分组表现。");
    if (data.rows) notes.push(data.overall.count ?
      "分析完成，" + data.overall.count + " 个有效窗口。" :
      "没有完整的观察窗口，请查看下方排除原因，或尝试较短期限。");
    $("feedback").textContent = notes.join(" ");
  }

  function renderGroups(data) {
    const total = data.overall;
    const name = $("dimension").selectedOptions[0].textContent;
    $("result-title").textContent = name + " · 后续 " + data.horizon + " 日表现";
    $("sample-label").textContent = (demo ? "模拟沪深 300" : "沪深 300") + "　/　截至 " + data.cutoff;
    $("summary").replaceChildren(...[
      ["有效样本", total.count], ["平均涨跌幅", pct(total.mean)],
      ["涨跌幅中位数", pct(total.median)], ["上涨比例", rate(total.up_rate)]
    ].map(([label, value]) => {
      const item = element("div", label);
      item.append(element("strong", value));
      return item;
    }));
    const groups = $("groups");
    const fields = ["分组", "样本数", "平均涨跌幅", "中位数", "上涨比例", "均值差"];
    const header = element("div", "", "group headings");
    header.append(...fields.map(text => element("span", text)));
    groups.replaceChildren(header);
    const max = Math.max(...data.groups.map(g => Math.abs(g.mean)), 0.001);
    const hints = data.dimension === "quadrant" ?
      ["赚钱低 · 热情低", "赚钱低 · 热情高", "赚钱高 · 热情低", "赚钱高 · 热情高"] : [];
    data.groups.forEach((g, i) => {
      const row = element("div", "", "group");
      const title = element("strong", g.group);
      if (hints.length) title.append(element("small", hints[i] + "（50 分起为高）"));
      const count = element("span", g.count + " 个");
      if (g.count && g.count < 10) count.append(element("small", "小样本"));
      const mean = element("strong", pct(g.mean), "mean " + color(g.mean));
      const track = element("span", "", "track");
      const bar = element("i", "");
      bar.style.width = Math.abs(g.mean) / max * 50 + "%";
      bar.style[g.mean < 0 ? "right" : "left"] = "50%";
      track.append(bar);
      mean.prepend(track);
      row.append(title, count, mean, element("span", pct(g.median)), element("span", rate(g.up_rate)),
        element("span", g.difference == null ? "—" : signed(g.difference)));
      [...row.children].forEach((col, j) => { col.dataset.label = fields[j]; });
      groups.append(row);
    });
  }

  function renderPage() {
    const value = $("filter").value;
    const subset = rows.filter(r => !value || (value === "excluded" ? r.status !== "ok" :
      r.status === "ok" && (value === "valid" || r.group === value)));
    const size = 10;
    const pages = Math.max(1, Math.ceil(subset.length / size));
    $("daily").replaceChildren(...subset.slice(page * size, (page + 1) * size).map(r => {
      const tr = element("tr", "");
      const status = reasons[r.status] + (r.gap ? " · " + r.gap : "") +
        (r.reason ? " · " + r.reason : "");
      const fields = r.changes ? r.changes.map(n => n == null ? "—" : signed(n)) :
        "score" in r ? [fixed(r.score), r.titles == null ? "—" : r.hits+" / "+r.titles] :
        [fixed(r.money), fixed(r.attention)];
      tr.append(...[r.day, ...fields, r.group, r.end, pct(r.change), status]
        .map((v, i) => element("td", v ?? "—", i === 5 ? color(r.change) : "")));
      return tr;
    }));
    $("page").textContent = subset.length + " 条 · " + (page + 1) + " / " + pages;
    $("prev").disabled = page === 0;
    $("next").disabled = page + 1 >= pages;
  }

  function showReport(data) {
    renderGroups(data);
    rows = data.rows;
    page = 0;
    $("reasons").textContent = Object.entries(data.counts).map(([k,v]) => reasons[k] + " " + v).join("　·　");
    $("filter").replaceChildren(new Option("全部快照", ""), new Option("有效样本", "valid"),
      new Option("已排除", "excluded"), ...data.groups.filter(g => g.count)
        .map(g => new Option(g.group + " · " + g.count, g.group)));
    renderPage();
    $("report").hidden = false;
  }

  async function load(run) {
    active?.abort();
    const controller = active = new AbortController();
    $("topic-note").hidden = $("guide").hidden = $("report").hidden = $("reload").hidden = true;
    $("analyze").disabled = true;
    $("error").textContent = "";
    $("feedback").textContent = run ? "正在计算后续表现…" : "正在核对本地快照…";
    document.querySelector(".coverage").hidden = !run;
    const params = new URLSearchParams({demo, dimension: $("dimension").value});
    if ($("cutoff").value) params.set("as_of", $("cutoff").value);
    if (run) params.set("horizon", form.elements.horizon.value);
    try {
      const response = await fetch("/api/v1/research/market-sentiment?" + params,
        {signal: controller.signal, cache: "no-store"});
      if (!response.ok) throw Error(response.status);
      const data = await response.json();
      if (controller !== active) return;
      $("cutoff").max = data.latest;
      $("cutoff").value = data.cutoff;
      document.querySelector(".coverage").hidden = false;
      coverage(data);
      if (data.rows) showReport(data);
      $("analyze").disabled = data.status !== "ready";
    } catch (error) {
      if (controller !== active) return;
      $("feedback").textContent = "";
      $("error").textContent = error.message === "422" ? "请检查截至日期和观察期限。" : "暂时无法读取快照或交易日历，请稍后重试。";
      $("reload").hidden = false;
    }
  }

  $("filter").onchange = () => { page = 0; renderPage(); };
  $("prev").onclick = () => { page--; renderPage(); };
  $("next").onclick = () => { page++; renderPage(); };
  $("reload").onclick = () => load(false);
  form.onsubmit = event => { event.preventDefault(); load(true); };
  form.onchange = event => {
    if (event.target.name === "horizon" && !$("analyze").disabled) {
      $("report").hidden = true;
      $("feedback").textContent = "观察期限已更改，请点击「分析样本」。";
      return;
    }
    load(false);
  };
  load(false);
})();
