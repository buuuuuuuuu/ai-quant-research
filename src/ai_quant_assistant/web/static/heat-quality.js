(() => {
  const root = document.querySelector("main.hq");
  const demo = root.dataset.demo === "1";
  const $ = id => document.getElementById("hq-" + id);
  const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
  const STATUS_LABEL = {complete:"完整", partial:"部分/异常", missing:"缺失", verified:"校验通过", empty:"归档为空", mismatch:"存在差异", failed:"失败"};
  const SRC_LABEL = {verified:"已核验主源", verified_subset:"部分字段备用", candidate:"候选源", unverified:"未核验"};
  let rev = 0;
  let selectedDay = root.dataset.day || "";
  let payload = null;

  function linkUrl(path, day) {
    const q = new URLSearchParams();
    if (demo) q.set("demo", "true");
    if (day) q.set("day", day);
    const qs = q.toString();
    return qs ? `${path}?${qs}` : path;
  }

  function syncNavLinks(day) {
    if ($("back")) $("back").href = linkUrl("/market/heat", day);
    if ($("sources-link")) $("sources-link").href = linkUrl("/market/heat/sources", day);
    if ($("sources-link2")) $("sources-link2").href = linkUrl("/market/heat/sources", day);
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

  function renderDetail(day) {
    const row = (payload?.rows || []).find(r => r.date === day);
    if (!row) {
      $("detail-date").textContent = "未选择日期";
      $("detail-body").innerHTML = '<p class="heat-note">当前窗口内没有该日记录。</p>';
      syncNavLinks(selectedDay);
      return;
    }
    selectedDay = row.date;
    syncNavLinks(selectedDay);
    $("detail-date").textContent = `${row.date} · ${STATUS_LABEL[row.status] || row.status}`;
    for (const tr of $("days-table").querySelectorAll("tr.hq-row")) {
      tr.classList.toggle("active", tr.dataset.date === row.date);
    }
    const missing = row.missing_fields?.length ? row.missing_fields.map(esc).join("、") : "无";
    const errors = row.errors?.length ? row.errors.map(esc).join("；") : "无";
    const conflictHtml = row.conflict_count
      ? `${row.conflict_count} 只（${(row.conflicts || []).slice(0, 8).map(c => `${esc(c.code)}:${esc((c.pools||[]).join("/"))}`).join("，")}）`
      : "无";
    $("detail-body").innerHTML = `<dl class="hq-detail-list">
      <div><dt>状态与版本</dt><dd><span class="hq-tag ${esc(row.status)}">${esc(STATUS_LABEL[row.status] || row.status)}</span> ${esc(row.version || "—")}</dd></div>
      <div><dt>来源</dt><dd>${esc(row.source || "—")}</dd></div>
      <div><dt>行情时间 / 采集时间</dt><dd>${esc(row.market_time || "—")} / ${esc(row.fetched_at || row.observed || "—")}</dd></div>
      <div><dt>实际可用 / 发布时间</dt><dd>${esc(row.available_at || "—")} / ${esc(row.published_at || "—")}</dd></div>
      <div><dt>跨池冲突证据</dt><dd>${conflictHtml}</dd></div>
      <div><dt>缺失字段</dt><dd>${missing}</dd></div>
      <div><dt>失败原因 / 警告</dt><dd>${errors}</dd></div>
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
      ["部分/冲突", d.partial_count ?? "—", d.conflict_days ? `含冲突 ${d.conflict_days} 日` : "存在缺项或冲突"],
      ["缺失天数", d.missing_count ?? "—", "未采集"],
      ["最近成功", d.last_success_at ? d.last_success_at.slice(5, 16).replace("T", " ") : "—", "北京时间"],
    ];
    $("kpis").innerHTML = kpis.map(([k, v, sub]) =>
      `<div><span>${esc(k)}</span><strong>${esc(v)}</strong><small>${esc(sub)}</small></div>`
    ).join("");
    $("note").hidden = !d.completeness_note;
    $("note").textContent = d.completeness_note || "";
    $("row-count").textContent = d.calendar_known ? `共 ${(d.rows || []).length} 个交易日` : "日历未知";

    $("by-source").innerHTML = `<table><thead><tr><th>来源</th><th>必需</th><th>启用</th><th>到期时刻</th><th>完整 / 应采</th><th>完整率</th><th>说明</th></tr></thead><tbody>` +
      (d.by_source || []).map(s => `<tr>
        <td><strong>${esc(s.label)}</strong></td>
        <td>${s.required ? "是" : "可选"}</td>
        <td>${s.enabled ? "已启用" : "未启用"}</td>
        <td>${esc(s.due_time)}</td>
        <td>${s.enabled && s.due_days != null ? `${s.complete_days ?? "—"}/${s.due_days}` : "—"}</td>
        <td>${s.completeness_rate != null ? s.completeness_rate.toFixed(1) + "%" : "—"}</td>
        <td>${esc(s.note)}</td>
      </tr>`).join("") + `</tbody></table>`;

    if (!d.rows?.length) {
      $("days-table").innerHTML = '<p class="heat-note">当前区间暂无归档记录或交易日历尚未同步。</p>';
    } else {
      const body = d.rows.slice().reverse().map(r => `<tr class="hq-row${r.date===selectedDay?" active":""}" data-date="${esc(r.date)}">
        <td><button type="button" class="hq-row-btn" data-pick="${esc(r.date)}">${esc(r.date)}</button></td>
        <td><span class="hq-tag ${esc(r.status)}">${esc(STATUS_LABEL[r.status] || r.status)}</span>${r.conflict_count ? " ⚠" : ""}</td>
        <td>${esc(r.version || "—")}</td>
        <td>${esc((r.missing_fields || []).length ? r.missing_fields.join("、") : "无")}</td>
        <td>${esc(r.available_at ? r.available_at.slice(11, 19) : "—")}</td>
      </tr>`).join("");
      $("days-table").innerHTML = `<table><thead><tr><th>交易日</th><th>状态</th><th>版本</th><th>缺失字段</th><th>可用时刻</th></tr></thead><tbody>${body}</tbody></table>`;
    }

    const fails = d.archive_failures || [];
    $("failures-card").hidden = !fails.length;
    if (fails.length) {
      $("failures").innerHTML = `<table><thead><tr><th>日期</th><th>阶段</th><th>原因</th><th>记录时间</th></tr></thead><tbody>` +
        fails.slice().reverse().map(f => `<tr><td>${esc(f.date)}</td><td>${esc(f.stage)}</td><td>${esc(f.reason)}</td><td>${esc(f.recorded_at)}</td></tr>`).join("") +
        `</tbody></table>`;
    }

    $("sources").innerHTML = `<table><thead><tr><th>来源</th><th>状态</th><th>说明</th></tr></thead><tbody>` +
      (d.candidate_sources || []).map(s =>
        `<tr><td>${esc(s.name)}</td><td><span class="hq-tag ${esc(s.status)}">${esc(SRC_LABEL[s.status] || s.status)}</span></td><td>${esc(s.note)}</td></tr>`
      ).join("") + `</tbody></table>`;

    $("fields").innerHTML = `<table><thead><tr><th>字段</th><th>来源</th><th>已落盘</th><th>保存位置</th><th>缺失含义</th><th>可回补区间</th><th>下游指标</th></tr></thead><tbody>` +
      (d.field_dictionary || []).map(f =>
        `<tr><td><strong>${esc(f.field)}</strong></td><td>${esc(f.source)}</td><td>${f.persisted ? "是" : "否（预留）"}</td><td><code>${esc(f.location)}</code></td><td>${esc(f.missing_meaning)}</td><td>${esc(f.backfill)}</td><td>${esc(f.downstream)}</td></tr>`
      ).join("") + `</tbody></table>`;

    $("templates").innerHTML = `<table><thead><tr><th>时间（北京）</th><th>任务</th><th>日历口径</th><th>状态</th><th>最近运行</th>${demo?"":"<th>操作</th>"}<th>说明</th></tr></thead><tbody>` +
      (d.schedule_templates || []).map(t => {
        const chHtml = t.code === "live_opinion"
          ? `<div class="hq-opinion-chs" style="margin-top:6px;display:flex;gap:10px;flex-wrap:wrap;font-size:12px">` +
            [["vote","百度投票"],["forum","股吧抽样"],["snowball","雪球讨论"]].map(([ck, cl]) => {
              const on = Boolean(t.channels && t.channels[ck]);
              return `<label style="display:inline-flex;align-items:center;gap:4px"><input type="checkbox" data-op-ch="${ck}" ${on?"checked":""} ${demo?"disabled":""}>${cl}</label>`;
            }).join("") +
            (demo ? "" : ` <button type="button" data-save-op-ch="1">保存渠道</button>`) +
            `</div>`
          : "";
        return `<tr><td>${esc(t.time)}</td><td><strong>${esc(t.label)}</strong>${chHtml}</td><td>${t.calendar === "trading_days" ? "交易日" : "自然日"}</td><td>${t.enabled ? "已开启" : "已关闭"}</td><td>${esc(t.last_status || "idle")}</td>` +
        (demo ? "" : `<td><button type="button" data-toggle-sched="${esc(t.code)}" data-next="${t.enabled?"0":"1"}">${t.enabled?"关闭":"开启"}</button></td>`) +
        `<td>${esc(t.description)}</td></tr>`;
      }).join("") + `</tbody></table>`;

    // P1-3: When a specific historical day was requested and is missing from rows, NEVER auto-jump to latest!
    if (selectedDay && !(d.rows || []).some(r => r.date === selectedDay)) {
      $("detail-date").textContent = `${selectedDay} · 缺失`;
      $("detail-body").innerHTML = `<p class="heat-note">所选历史日期 ${esc(selectedDay)} 在当前窗口内无归档记录（未自动跳转最新日期）。</p>`;
      syncNavLinks(selectedDay);
    } else {
      const pick = selectedDay || (d.rows?.[d.rows.length - 1]?.date || "");
      renderDetail(pick);
    }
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

  function showDrillResult(res, prefix) {
    $("drill-card").hidden = false;
    $("drill-badge").textContent = STATUS_LABEL[res.status] || res.status;
    const inc = res.backup_mode === "incremental"
      ? `（增量：新增复制 ${res.copied_files ?? 0} 个，复用 ${res.reused_files ?? 0} 个）`
      : "";
    $("drill-body").textContent = `${prefix}${res.note}${inc} 已校验 ${res.verified_files ?? 0}/${res.checked_files ?? 0} 个文件，总体积 ${((res.total_bytes || 0) / 1024).toFixed(1)} KB，时间 ${res.checked_at || res.created_at || "—"}。`;
  }

  $("days").onchange = load;
  $("days-table").onclick = e => {
    const btn = e.target.closest("[data-pick]");
    if (btn) renderDetail(btn.dataset.pick);
  };
  $("templates").onclick = async e => {
    if (demo) return;
    const saveCh = e.target.closest("[data-save-op-ch]");
    if (saveCh) {
      const boxes = [...$("templates").querySelectorAll("[data-op-ch]")];
      const channels = {};
      for (const b of boxes) channels[b.dataset.opCh] = b.checked;
      const anyOn = Object.values(channels).some(Boolean);
      if (!anyOn) {
        $("error").textContent = "请至少选择一个独立舆情渠道（百度投票 / 股吧抽样 / 雪球讨论），否则任务到期将自动跳过。";
        if (!confirm("当前未选择任何独立舆情渠道，保存后任务到期将自动跳过。确认保存？")) return;
      } else {
        $("error").textContent = "";
      }
      try {
        await api("/api/v1/market-heat/quality/schedules/live_opinion", {}, {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({confirm: true, channels}),
        });
        $("status").textContent = anyOn ? "独立舆情渠道配置已保存。" : "已保存（未启用任何渠道，到期将跳过）。";
        await load();
      } catch (err) {
        $("error").textContent = err.message;
      }
      return;
    }
    const btn = e.target.closest("[data-toggle-sched]");
    if (!btn) return;
    const enable = btn.dataset.next === "1";
    const code = btn.dataset.toggleSched;
    const payloadBody = {confirm: true, enabled: enable};
    if (code === "live_opinion" && enable) {
      const boxes = [...$("templates").querySelectorAll("[data-op-ch]")];
      const channels = {};
      for (const b of boxes) channels[b.dataset.opCh] = b.checked;
      const anyOn = Object.values(channels).some(Boolean);
      if (!anyOn) {
        $("error").textContent = "请先勾选至少一个独立舆情渠道（百度投票 / 股吧抽样 / 雪球讨论）后再开启任务。";
        return;
      }
      // Atomically persist selected channels together with enabled=true (P1-4).
      payloadBody.channels = channels;
    }
    if (!confirm(`确认${enable ? "开启" : "关闭"}归档调度任务「${code}」？不会改动现有每日同步计划。`)) return;
    try {
      await api(`/api/v1/market-heat/quality/schedules/${encodeURIComponent(code)}`, {}, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(payloadBody),
      });
      await load();
    } catch (err) {
      $("error").textContent = err.message;
    }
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
        showDrillResult(res, "");
        $("status").textContent = "";
      } catch (e) {
        $("status").textContent = "";
        $("error").textContent = e.message;
      } finally {
        $("drill").disabled = false;
      }
    };
  }
  if (!demo && $("backup")) {
    $("backup").onclick = async () => {
      if (!confirm("确认创建一份经过 SHA-256 校验的市场热度归档增量备份？")) return;
      $("backup").disabled = true;
      $("status").textContent = "正在创建归档备份…";
      $("error").textContent = "";
      try {
        const res = await api("/api/v1/market-heat/quality/backup", {}, {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({confirm: true}),
        });
        showDrillResult(res, res.backup_id ? `备份编号 ${res.backup_id}：` : "");
        $("status").textContent = "";
      } catch (e) {
        $("status").textContent = "";
        $("error").textContent = e.message;
      } finally {
        $("backup").disabled = false;
      }
    };
  }
  if (!demo && $("retry")) {
    $("retry").onclick = async () => {
      const target = selectedDay || "";
      if (!confirm(`确认针对 ${target || "今日"} 执行缺项重试修复归档？（不会覆盖已完整的版本）`)) return;
      $("retry").disabled = true;
      $("status").textContent = "正在执行缺项重试…";
      $("error").textContent = "";
      try {
        const res = await api("/api/v1/market-heat/quality/retry-missing", {}, {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({confirm: true, day: target || null, allow_network: true}),
        });
        $("status").textContent = `重试结果：${res.status}（版本 ${res.version || "—"}）${res.error ? " · " + res.error : ""}`;
        await load();
      } catch (e) {
        $("status").textContent = "";
        $("error").textContent = e.message;
      } finally {
        $("retry").disabled = false;
      }
    };
  }
  load();
})();
