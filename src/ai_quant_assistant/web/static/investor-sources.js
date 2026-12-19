(() => {
  "use strict";
  const root = document.querySelector(".sources");
  const demo = root.dataset.demo === "1";
  const cards = Array.from(root.querySelectorAll("[data-source]"));
  const labels = {
    ready: "有样本", partial: "备用答复", empty: "无样本", unchecked: "未检查", failed: "检查失败",
    checking: "检查中", reading: "读取中", invalid: "代码有误", unavailable: "未完成",
  };
  const examples = {
    fans: { count: 30, new_mean: 34.25, loyal_mean: 65.75 },
    irm: { count: 20, answered: 16, start: "2026-12-09", end: "2026-12-18" },
    sse: { questions: { companies: 4, total: 1216 }, replies: { companies: 4, total: 993 } },
  };

  function append(parent, tag, value) {
    const node = document.createElement(tag);
    node.textContent = value;
    parent.append(node);
    return node;
  }

  function metrics(out, source, data) {
    const list = append(out, "dl", "");
    function metric(label, value) {
      const group = append(list, "div", "");
      append(group, "dt", label);
      append(group, "dd", value);
    }
    if (source === "fans") {
      metric("新晋粉丝均值", data.new_mean.toFixed(2) + "%");
      metric("铁杆粉丝均值", data.loyal_mean.toFixed(2) + "%");
      metric("历史样本", data.count + " 条");
    } else if (source === "irm" && data.sample_source === "eastmoney_irm") {
      metric("东方财富转载 · 互动易答复", data.reply_count + " 条");
      metric("最早答复", data.reply_start);
      metric("最新答复", data.reply_end);
      append(out, "small", "仅统计「问董秘」首页已答复记录，无法计算提问总数、未回复数和回复率。");
    } else if (source === "irm") {
      metric("提问", data.count + " 条");
      metric("已回复", data.answered + " 条");
      metric("未回复", (data.count - data.answered) + " 条");
      append(out, "small", "提问日期 " + data.start + " 至 " + data.end);
    } else {
      for (const [name, group] of [["提问", data.questions], ["回复", data.replies]]) {
        metric(name + "榜 · " + group.companies + " 家公司", group.total.toLocaleString("zh-CN") + " 条");
      }
    }
  }

  const stamp = time => time.slice(0, 19).replace("T", " ");
  function show(card, record) {
    const { status, checked, message, last_success: last } = record;
    const out = card.querySelector(".result");
    out.replaceChildren();
    if (status === "unchecked") append(out, "span", "暂无本地记录，确认检查后获取样本。");
    if (status === "partial") {
      append(out, "strong", "已使用东方财富「问董秘」转载的互动易答复");
      const detail = append(out, "details", "");
      append(detail, "summary", "查看直连失败原因");
      append(detail, "span", message);
    } else if (message) append(out, "strong", message);
    if (checked) append(out, "span", "检查于 " + stamp(checked) + " · " + record.elapsed_ms + " ms");
    if (status === "ready" || status === "partial") metrics(out, card.dataset.source, record.data);
    for (const [label, prior] of [["上次成功", last], ["上次备用答复", record.last_partial]]) {
      if (!prior) continue;
      const past = append(out, "details", "");
      append(past, "summary", label + " · " + stamp(prior.checked) + "（历史样本）");
      metrics(past, card.dataset.source, prior.data);
    }
    if (card.dataset.source === "fans" && (demo || record.code)) {
      const link = append(out, "a", "查看投资者行为和关注走势 →");
      link.href = "/market/heat/behavior?" + (demo ? "demo=true" : "code=" + encodeURIComponent(record.code));
    }
    card.dataset.status = status;
    card.querySelector(".badge").textContent = labels[status];
    const count = key => cards.filter(c => c.dataset.status === key).length;
    root.querySelector("#summary").textContent = (demo ? "模拟 · " : "") +
      "有样本 " + (count("ready") + count("partial")) + " / " + cards.length +
      (count("partial") ? "（含备用 " + count("partial") + "）" : "") + "　无样本 " + count("empty") +
      "　失败 " + count("failed");
  }

  function valid(card) {
    const input = card.querySelector("input");
    if (!input || input.validity.valid) return true;
    show(card, { status: "invalid", message: card.dataset.source === "irm"
      ? "请输入以 00 或 30 开头的六位深市代码" : "请输入以 00、30、60 或 68 开头的六位沪深代码" });
    return false;
  }

  async function load(card, check = false) {
    const id = card.sequence = (card.sequence || 0) + 1;
    if (!valid(card)) return;
    const code = card.querySelector("input")?.value || "";
    const url = "/api/v1/market-heat/investor-sources/" + card.dataset.source;
    show(card, check ? { status: "checking", message: "正在联网检查…" }
      : { status: "reading", message: "正在读取本地记录…" });
    try {
      const response = check ? await fetch(url, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code, confirm: true }),
      }) : await fetch(url + "?code=" + encodeURIComponent(code), { cache: "no-store" });
      const data = await response.json();
      if (card.sequence !== id) return;
      if (!response.ok) {
        show(card, { status: "unavailable", message: typeof data.detail === "string"
          ? data.detail : "请求未完成，请检查代码和登录状态" });
      } else {
        if (data.code !== code || data.source !== card.dataset.source) throw new Error();
        show(card, data);
      }
    } catch {
      if (card.sequence === id) show(card, { status: "unavailable",
        message: "未能读取检查结果，请刷新查看本地记录" });
    }
  }

  async function run(selected) {
    const invalid = selected.find(card => !valid(card));
    if (invalid) return invalid.querySelector("input").focus();
    const names = selected.map(card => card.querySelector("h2").textContent +
      " " + (card.querySelector("input")?.value || "公司榜"));
    if (!window.confirm("确认本次由服务器联网检查？\n" + names.join("\n") +
        (selected.some(card => card.dataset.source === "irm")
          ? "\n互动易暂时不可用时，将查询巨潮股票目录或东方财富问董秘。" : "") +
        "\n仅保存汇总和状态，不修改收盘快照。")) return;
    const controls = root.querySelectorAll("button,input");
    controls.forEach(el => { el.disabled = true; });
    try {
      for (const card of selected) await load(card, true);
    } finally {
      controls.forEach(el => { el.disabled = false; });
    }
  }

  cards.forEach(card => {
    if (demo) {
      show(card, { status: "ready", message: "模拟样本", data: examples[card.dataset.source] });
      return;
    }
    card.querySelector("button").addEventListener("click", () => run([card]));
    const input = card.querySelector("input");
    if (input) {
      const key = "source-code-" + card.dataset.source;
      try {
        input.value = sessionStorage.getItem(key) || input.defaultValue;
      } catch { /* Browsers may block storage. */ }
      input.addEventListener("input", () => {
        if (input.validity.valid) {
          try { sessionStorage.setItem(key, input.value); } catch { /* Keep using the current code. */ }
        }
        load(card);
      });
    }
    load(card);
  });
  root.querySelector("#check-all")?.addEventListener("click", () => run(cards));
})();
