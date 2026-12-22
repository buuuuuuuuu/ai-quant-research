(() => {
  const root = document.querySelector("main.hq");
  const demo = root.dataset.demo === "1";
  const $ = id => document.getElementById("hq-" + id);
  const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
  const STATUS_LABEL = {complete:"完整", partial:"部分", missing:"缺失"};
  const SRC_LABEL = {verified:"已核验主源", verified_subset:"部分字段备用", candidate:"候选源", unverified:"未核验"};
  let rev = 0;
  let selectedDay = root.dataset.day || "";
  let payload = null;

  async function api(path, params={}, init={}) {
    const q = new URLSearchParams(params);
    if (demo) q.set("demo", "true");
    const res = await fetch(path + "?" + q, {cache:"no-store", ...init});
    if (res.status === 401) throw Error("登录已过期，请重新登录。");
    const json = await res.json();
    if (!res.ok) throw Error(json.detail || "读取失败");
    return json;
  }

  function renderDetail(day) {
    const row = (payload?.rows || []).find(r => r.date === day);
    if (!row) {
      $("detail-date").textContent = "未选择日期";
      $("detail-body").innerHTML = '<p class="heat-note">当前窗口内没有该日记录。</p>';
      return;
    }
    selectedDay = row.date;
    $("detail-date").textContent = `${row.date} · ${STATUS_LABEL[row.status] || row.status}`;
    for (const tr of $("days-table").querySelectorAll("tr.hq-row")) {
      tr.classList.toggle("active", tr.dataset.date === row.date);
    }
    const missing = row.missing_fields?.length ? row.missing_fields.map(esc).join("、") : "无";
    const errors = row.errors?.length ? row.errors.map(esc).join("；") : "无";
    $("detail-body").innerHTML = `<dl class="hq-detail-list">
      <div><dt>状态与版本</dt><dd><span class="hq-tag ${esc(row.status)}">${esc(STATUS_LABEL[row.status] || row.status)}</span> ${esc(row.version || "—")}</dd></div>
      <div><dt>来源</dt><dd>${esc(row.source || "—")}</dd></div>
      <div><dt>最近成功采集时间</dt><dd>${esc(row.observed || "—")}</dd></div>
      <div><dt>缺失字段</dt><dd>${missing}</dd></div>
      <div><dt>失败原因</dt><dd>${errors}</dd></div>
      <div><dt>可否补采</dt><dd>${esc(row.backfillable || "实时榜不可回补，其余视来源保留期")}</dd></div>
      <div><dt>相关任务</dt><dd>${esc(row.task_id || "—")}</dd></div>
    </dl>`;
  }

  function render() {
    const d = payload;
    const rate = d.completeness_rate == null ? "—" : d.completeness_rate.toFixed(1) + "%";
    const kpis = [
      ["完整率", rate, d.calendar_known ? `${d.complete_count ?? "—"}/${d.expected_count ?? "—"}` : "日历未知"],
      ["应采天数", d.expected_count ?? "—", d.calendar_known ? "已到期交易日" : "待同步日历"],
      ["完整天数", d.complete_count ?? "—", "全部必需字段通过"],
      ["部分天数", d.partial_count ?? "—", "存在可选缺项"],
      ["缺失天数", d.missing_count ?? "—", "未采集"],
      ["最近成功", d.last_success_at ? d.last_success_at.slice(5, 16).replace("T", " ") : "—", "北京时间"],
    ];
    $("kpis").innerHTML = kpis.map(([k, v, sub]) =>
      `<div><span>${esc(k)}</span><strong>${esc(v)}</strong><small>${esc(sub)}</small></div>`
    ).join("");
    $("note").hidden = !d.completeness_note;
    $("note").textContent = d.completeness_note || "";
    $("row-count").textContent = d.calendar_known ? `共 ${(d.rows || []).length} 个交易日` : "日历未知";

    if (!d.rows?.length) {
      $("days-table").innerHTML = '<p class="heat-note">当前区间暂无归档记录或交易日历尚未同步。</p>';
    } else {
      const body = d.rows.slice().reverse().map(r => `<tr class="hq-row${r.date===selectedDay?" active":""}" data-date="${esc(r.date)}">
        <td><button type="button" class="hq-row-btn" data-pick="${esc(r.date)}">${esc(r.date)}</button></td>
        <td><span class="hq-tag ${esc(r.status)}">${esc(STATUS_LABEL[r.status] || r.status)}</span></td>
        <td>${esc(r.version || "—")}</td>
        <td>${esc((r.missing_fields || []).length ? r.missing_fields.join("、") : "无")}</td>
        <td>${esc(r.observed ? r.observed.slice(11, 19) : "—")}</td>
      </tr>`).join("");
      $("days-table").innerHTML = `<table><thead><tr><th>交易日</th><th>状态</th><th>版本</th><th>缺失字段</th><th>采集时刻</th></tr></thead><tbody>${body}</tbody></table>`;
    }

    $("sources").innerHTML = `<table><thead><tr><th>来源</th><th>状态</th><th>说明</th></tr></thead><tbody>` +
      (d.candidate_sources || []).map(s =>
        `<tr><td>${esc(s.name)}</td><td><span class="hq-tag ${esc(s.status)}">${esc(SRC_LABEL[s.status] || s.status)}</span></td><td>${esc(s.note)}</td></tr>`
      ).join("") + `</tbody></table>`;

    $("fields").innerHTML = `<table><thead><tr><th>字段</th><th>来源</th><th>已落盘</th><th>保存位置</th><th>缺失含义</th><th>可回补区间</th><th>下游指标</th></tr></thead><tbody>` +
      (d.field_dictionary || []).map(f =>
        `<tr><td><strong>${esc(f.field)}</strong></td><td>${esc(f.source)}</td><td>${f.persisted ? "是" : "否（预留）"}</td><td><code>${esc(f.location)}</code></td><td>${esc(f.missing_meaning)}</td><td>${esc(f.backfill)}</td><td>${esc(f.downstream)}</td></tr>`
      ).join("") + `</tbody></table>`;

    $("templates").innerHTML = `<table><thead><tr><th>时间（北京）</th><th>任务</th><th>日历口径</th><th>默认状态</th><th>说明</th></tr></thead><tbody>` +
      (d.schedule_templates || []).map(t =>
        `<tr><td>${esc(t.time)}</td><td><strong>${esc(t.label)}</strong></td><td>${t.calendar === "trading_days" ? "交易日" : "自然日"}</td><td>${t.enabled ? "已开启" : "默认关闭"}</td><td>${esc(t.description)}</td></tr>`
      ).join("") + `</tbody></table>`;

    const pick = d.rows?.some(r => r.date === selectedDay) ? selectedDay : (d.rows?.[d.rows.length - 1]?.date || "");
    renderDetail(pick);
  }

  async function load() {
    const ticket = ++rev;
    $("error").textContent = "";
    $("status").textContent = "读取本地归档质量…";
    try {
      const res = await api("/api/v1/market-heat/quality", {days: $("days").value});
      if (ticket !== rev) return;
      payload = res;
      $("status").textContent = "";
      render();
    } catch (e) {
      if (ticket === rev) {
        $("status").textContent = "";
        $("error").textContent = e.message;
      }
    }
  }

  $("days").onchange = load;
  $("days-table").onclick = e => {
    const btn = e.target.closest("[data-pick]");
    if (btn) renderDetail(btn.dataset.pick);
  };
  if (!demo && $("drill")) {
    $("drill").onclick = async () => {
      if (!confirm("确认在隔离临时目录复制并核对全部市场热度归档文件的行数与 SHA-256 校验值？不会改动原文件或主库。")) return;
      $("drill").disabled = true;
      $("status").textContent = "正在执行隔离恢复校验…";
      $("error").textContent = "";
      try {
        const res = await api("/api/v1/market-heat/quality/restore-drill", {}, {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({confirm: true}),
        });
        $("drill-card").hidden = false;
        $("drill-badge").textContent = res.status === "verified" ? "校验通过" : "存在差异";
        $("drill-body").textContent = `${res.note} 已校验 ${res.verified_files}/${res.checked_files} 个文件，总体积 ${(res.total_bytes / 1024).toFixed(1)} KB，校验时间 ${res.checked_at}。`;
        $("status").textContent = "";
      } catch (e) {
        $("status").textContent = "";
        $("error").textContent = e.message;
      } finally {
        $("drill").disabled = false;
      }
    };
  }
  load();
})();
