/* Pure HTML view renderers for history, preflight, daily signal results, price charts, and data plans. */
(function (root) {
  function createRunCenterViews({ catalog, fmt, forms }) {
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
      display,
      titles,
      termHelp,
    } = fmt;
    const { ruleText } = forms;

    function scope(row) {
      const pool = row.pool;
      const identity = pool?.pool_id
        ? `${pool.pool_name || pool.pool_id || "未记录股票池"} · r${pool.pool_revision || pool.revision || "未知"}`
        : "";
      return `${esc(identity)}${identity ? "<br>" : ""}${row.symbols.length ? `${row.symbols.length} 只 · ${esc(row.symbols.slice(0, 6).join(" "))}${row.symbols.length > 6 ? " …" : ""}` : "历史范围未知"}`;
    }

    function table(rows, deletable = false) {
      if (!rows.length)
        return '<p class="empty-state">没有匹配的持久运行记录。</p>';
      return `<table class="center-table"><thead><tr><th>类型 / 身份</th><th>冻结范围</th><th>研究区间</th><th>状态 / 时间</th><th>操作</th></tr></thead><tbody>${rows.map((r) => `<tr><td>${esc(r.label)}<small><code>${esc(r.run_id || r.record_id)}</code></small></td><td>${scope(r)}</td><td>${esc(known(r.start_date))}<small>至 ${esc(known(r.end_date))}</small></td><td>${esc(labels[r.status] || r.status)}<small>${r.started_at ? "开始" : "创建"}：${esc(known(r.started_at || r.created_at))}</small><small>完成：${esc(known(r.completed_at))}</small><small>耗时：${r.duration_seconds == null ? "未记录" : esc(r.duration_seconds) + " 秒"}</small></td><td><a href="${esc(r.detail_url)}">查看详情</a><br><a href="${esc(r.copy_url)}">复制参数</a>${deletable && ["daily_signal", "factor_backtest"].includes(r.kind) && ["succeeded", "failed", "cancelled"].includes(r.status) && ["index", "task"].includes(r.source) ? `<br><button type="button" class="center-delete-button" data-delete-backtest data-source="${esc(r.source)}" data-record="${esc(r.record_id)}" data-run-id="${esc(r.run_id || r.record_id)}" data-label="${esc(r.label)}">删除记录与报告</button>` : ""}</td></tr>`).join("")}</tbody></table>`;
    }

    function renderValue(value) {
      if (value == null) return "未知";
      if (typeof value !== "object") return esc(value);
      if (Array.isArray(value) && value.length && typeof value[0] === "object") {
        const columns = [
          ...new Set(value.slice(0, 100).flatMap((x) => Object.keys(x || {}))),
        ].slice(0, 20);
        return `<div class="table-shell"><table><thead><tr>${columns.map((k) => `<th>${esc(catalog.fields[k] || titles[k] || k)}</th>`).join("")}</tr></thead><tbody>${value
          .slice(0, 100)
          .map(
            (r) =>
              `<tr>${columns.map((k) => `<td>${esc(display(r[k], k))}</td>`).join("")}</tr>`,
          )
          .join(
            "",
          )}</tbody></table></div>${value.length > 100 ? "<p>仅展示前 100 条，请打开原结果或导出查看其余记录。</p>" : ""}`;
      }
      if (value && !Array.isArray(value))
        return `<dl class="center-meta">${Object.entries(value)
          .map(
            ([k, v]) =>
              `<div><dt>${esc(catalog.fields[k] || titles[k] || k)}</dt><dd>${typeof v === "object" && v !== null ? `<details><summary>查看内容</summary>${renderValue(v)}</details>` : esc(display(v, k))}</dd></div>`,
          )
          .join("")}</dl>`;
      return `<pre>${esc(JSON.stringify(value, null, 2))}</pre>`;
    }

    function preflightProblems(report = {}) {
      const seen = new Set();
      return (Array.isArray(report.recommendations) ? report.recommendations : [])
        .filter((item) => {
          const identity =
            item.code || `${item.title || ""}|${item.explanation || ""}`;
          if (seen.has(identity)) return false;
          seen.add(identity);
          return true;
        })
        .map((item) => ({
          ...item,
          code: item.code || "unknown_problem",
          field: item.field || null,
          action_kind: item.action_kind || null,
        }));
    }

    function preflightAction(item) {
      if (
        item.action_kind === "update_field" &&
        item.field &&
        item.suggested_value != null
      )
        return `<button type="button" data-preflight-action="update-field" data-field="${esc(item.field)}" data-value="${esc(item.suggested_value)}">采用建议值：${esc(item.suggested_value)}</button>`;
      if (item.action_kind === "edit_field" && item.field)
        return `<button type="button" data-preflight-action="focus-field" data-field="${esc(item.field)}">修改${esc(titles[item.field] || item.field)}</button>`;
      if (
        ["data_plan", "inspect_price_gaps", "verify_price_gaps"].includes(
          item.action_kind,
        )
      )
        return '<button type="button" data-preflight-action="show-plan">生成并查看处理计划（只生成计划、不联网）</button>';
      if (item.action_kind === "edit_candidate_factors")
        return '<button type="button" data-preflight-action="focus-section" data-target="center-daily-candidates">修改候选因子</button>';
      return "";
    }

    function preflightBlockingGroups(report = {}) {
      const checks = Array.isArray(report.checks) ? report.checks : [];
      const raw = Array.isArray(report.blockers) ? report.blockers : [];
      const handled = new Set();
      const groups = new Map();
      for (const check of checks) {
        if (check.satisfied === true || check.severity !== "blocking") continue;
        const original = `${check.symbol || ""} ${check.dataset}: ${check.reason || ""}`;
        const gapIdentity = (check.gap_details || [])
          .map((item) => `${item.date}:${item.classification}`)
          .sort()
          .join("|");
        const mergeAdjustments = check.dataset === "daily_bar" && gapIdentity;
        const identity = mergeAdjustments
          ? [
              check.symbol || check.security_id,
              check.dataset,
              check.required_start,
              check.required_end,
              check.reason,
              gapIdentity,
            ].join("|")
          : [
              check.symbol || check.security_id,
              check.dataset,
              check.adjustment,
              check.metric,
              check.reason,
            ].join("|");
        const existing = groups.get(identity) || {
          symbol: check.symbol || check.security_id || "未知对象",
          dataset: check.dataset || "未知检查",
          reason: check.reason || "原因未记录",
          adjustments: new Set(),
        };
        if (check.adjustment) existing.adjustments.add(check.adjustment);
        groups.set(identity, existing);
        handled.add(original);
      }
      const result = [...groups.values()].map((item) => {
        const adjustments = [...item.adjustments].sort();
        const scopeLabel =
          adjustments.length > 1
            ? `（${adjustments.join("/")}共同）`
            : adjustments.length
              ? `（${adjustments[0]}）`
              : "";
        return {
          text: `${item.symbol} ${item.dataset}${scopeLabel}: ${item.reason}`,
        };
      });
      const seen = new Set(result.map((item) => item.text));
      for (const item of raw) {
        if (handled.has(item) || seen.has(item)) continue;
        seen.add(item);
        result.push({ text: item });
      }
      return result;
    }

    function renderPreflight(report = {}) {
      const checks = Array.isArray(report.checks) ? report.checks : [];
      const blockers = Array.isArray(report.blockers) ? report.blockers : [];
      const warnings = Array.isArray(report.warnings) ? report.warnings : [];
      const recommendations = preflightProblems(report);
      const ready = report.ready === true || report.status === "ready";
      const tone = ready ? (warnings.length ? "warning" : "ready") : "blocked";
      const heading = ready
        ? warnings.length
          ? "研究数据预检：可以提交，但请先阅读提示"
          : "研究数据预检：可以提交"
        : "研究数据预检：暂不能提交";
      const explanation = ready
        ? "预检只核对数据与参数，不会自动运行研究、下载数据或修改配置。"
        : "当前不会执行回测。请按下面建议修改参数或补齐数据，然后重新点击“研究数据预检”。";
      const affected = Array.isArray(report.affected_symbols)
        ? report.affected_symbols
        : [];
      const count = Number.isInteger(report.blocking_check_count)
        ? report.blocking_check_count
        : blockers.length;
      const summary = ready
        ? `${checks.length} 项检查 · ${warnings.length} 项提示`
        : `${recommendations.length ? `${recommendations.length} 类问题` : `${count} 项问题`}${recommendations.length && count && count !== recommendations.length ? ` · ${count} 项原始检查未通过` : ""}${affected.length ? ` · ${affected.length} 只股票受影响` : ""}`;
      const advice = recommendations.length
        ? `<section class="preflight-recommendations" aria-label="处理建议">${recommendations
            .map(
              (item, index) =>
                `<article class="preflight-problem" data-problem-code="${esc(item.code)}"><h4>${index + 1}. ${esc(item.title || "需要处理")}</h4><p>${esc(item.explanation || "未提供原因")}</p><p><strong>怎么处理：</strong>${esc(item.action || "查看阻断明细后调整")}</p>${item.network_required_for_resolution ? '<p class="muted">查看问题和创建计划不会联网；只有明确确认补齐后才访问数据提供方。</p>' : ""}<div class="problem-actions">${preflightAction(item)}</div></article>`,
            )
            .join("")}</section>`
        : !ready && blockers.length
          ? '<p class="preflight-no-advice">请根据下方阻断明细调整参数或补齐数据。</p>'
          : "";
      const datasetLabels = {
        trading_calendar: "交易日历",
        benchmark_daily_bar: "基准日线",
        daily_bar: "股票日线",
        financial_metric: "财务因子",
        security_master: "证券目录",
        universe_history: "历史范围/行业",
      };
      const statusLabels = {
        ready: "已就绪",
        missing: "缺失",
        unknown: "无法确认",
        not_applicable: "不适用",
      };
      const adjustmentLabels = {
        none: "不复权（none）",
        qfq: "前复权（qfq）",
        hfq: "后复权（hfq）",
      };
      const range = (item, prefix) => {
        const start = item[prefix + "_start"];
        const end = item[prefix + "_end"];
        if (!start && !end) return "未记录";
        return `${known(start)} 至 ${known(end)}`;
      };
      const checkTable = checks.length
        ? `<section><h3>默认检查结果</h3><div class="preflight-filter" data-preflight-filter hidden><span data-preflight-filter-label tabindex="-1"></span><button type="button" data-clear-problem-filter>显示全部检查</button></div><div class="table-shell"><table class="preflight-checks"><thead><tr><th>对象</th><th>检查项</th><th>口径 / 因子</th><th>需要覆盖</th><th>本地覆盖</th><th>状态与原因</th></tr></thead><tbody>${checks
            .slice(0, 100)
            .map((item) => {
              const detail = item.metric
                ? factorName(item.metric)
                : adjustmentLabels[item.adjustment] || known(item.adjustment);
              const localRange = range(item, "actual");
              const listing = item.list_date
                ? `<small>上市：${esc(item.list_date)}</small>`
                : "";
              const missing =
                item.missing_count == null
                  ? ""
                  : `<small>缺口：${esc(item.missing_count)}</small>`;
              const gapLabels = {
                verified_suspension: "已核验停牌",
                missing_bar: "真实行情缺失",
                calendar_mismatch: "交易日历冲突",
                unverified_gap: "暂时无法核验",
              };
              const gaps = (item.gap_details || [])
                .slice(0, 20)
                .map(
                  (gap) =>
                    `<li>${esc(gap.date)} · ${esc(gapLabels[gap.classification] || `${gap.classification}（暂无中文说明）`)} · ${esc(gap.reason || "原因未记录")}${gap.source ? ` · ${esc(gap.source)}` : ""}</li>`,
                )
                .join("");
              const verifyLink = (item.gap_details || []).some(
                (gap) => gap.classification === "unverified_gap",
              )
                ? `<p><a href="/data?managed=${encodeURIComponent(item.symbol || "")}#managed-stock-panel">前往数据与股票池，明确确认核验停牌状态</a></p>`
                : "";
              const gapDetails = gaps
                ? `<details><summary>查看缺失日期与分类</summary><ul>${gaps}</ul>${item.gap_details_truncated ? `<p>另有 ${esc(item.gap_details_truncated)} 条未显示。</p>` : ""}${verifyLink}</details>`
                : "";
              const problemAction =
                item.dataset === "daily_bar" &&
                item.status !== "ready" &&
                /^[0-9]{6}$/.test(item.symbol || "")
                  ? `<button type="button" data-show-problem="${esc(item.symbol)}">只看这只股票的问题</button> <button type="button" data-exclude-problem="${esc(item.symbol)}">从本次研究排除</button>`
                  : "";
              return `<tr data-check-symbol="${esc(item.symbol || "")}" data-check-status="${esc(item.status || "")}"><td>${esc(known(item.symbol || item.security_id))}${listing}</td><td>${esc(datasetLabels[item.dataset] || item.dataset || "未知检查")}</td><td>${esc(detail)}</td><td>${esc(range(item, "required"))}</td><td>${esc(localRange)}${missing}</td><td><strong>${esc(statusLabels[item.status] || item.status || "未知")}</strong><small>${esc(item.reason || "未提供原因")}</small>${gapDetails}${problemAction}</td></tr>`;
            })
            .join("")}</tbody></table></div>${checks.length > 100 ? "<p>仅展示前 100 项检查。</p>" : ""}</section>`
        : "";
      const blockerGroups = preflightBlockingGroups(report);
      const blockerDetails = blockerGroups.length
        ? `<details ${recommendations.length ? "" : "open"}><summary>查看用户可处理问题（${blockerGroups.length} 组；底层 ${blockers.length} 项）</summary><ul>${blockerGroups.map((item) => `<li>${esc(item.text)}</li>`).join("")}</ul></details>`
        : "";
      const warningDetails = warnings.length
        ? `<details><summary>查看风险提示（${warnings.length}）</summary><ul>${warnings.map((item) => `<li>${esc(item)}</li>`).join("")}</ul></details>`
        : "";
      const diagnostic = {
        checked_at: report.checked_at,
        input: report.input,
        required_datasets: report.required_datasets,
        signal_count: report.signal_count,
        signal_cutoff: report.signal_cutoff,
        financial_warmup_start: report.financial_warmup_start,
        technical_warmup_start: report.technical_warmup_start,
        technical_warmup_trading_days: report.technical_warmup_trading_days,
        technical_warmup_explanation: report.technical_warmup_explanation,
        financial_validity_rule: report.financial_validity_rule,
        missing_policy: report.missing_policy,
        checks,
      };
      return `<section class="preflight-summary ${tone}" aria-live="polite"><header><div><p class="preflight-kicker">${esc(report.status_label || (ready ? "可以运行" : "预检阻断"))}</p><h2>${heading}</h2></div><strong class="preflight-count">${esc(summary)}</strong></header><p>${explanation}</p>${advice}${checkTable}${blockerDetails}${warningDetails}<details><summary>查看冻结参数与完整诊断</summary>${renderValue(diagnostic)}</details></section>`;
    }

    function dailySignalTimeline(signals = [], orders = []) {
      const used = new Set();
      const rows = [];
      for (const signal of signals) {
        const matches = orders
          .map((order, index) => ({ order, index }))
          .filter(
            ({ order }) =>
              order.symbol === signal.symbol &&
              String(order.signal_date || "") ===
                String(signal.signal_date || "") &&
              String(order.side || "") === String(signal.action || ""),
          );
        if (!matches.length) rows.push({ signal, order: null });
        for (const match of matches) {
          used.add(match.index);
          rows.push({ signal, order: match.order });
        }
      }
      orders.forEach((order, index) => {
        if (!used.has(index)) rows.push({ signal: null, order });
      });
      return rows.sort((a, b) =>
        String(b.order?.execution_date || b.signal?.signal_date || "").localeCompare(
          String(a.order?.execution_date || a.signal?.signal_date || ""),
        ),
      );
    }

    function sizingReference(signal, order) {
      if ((order?.side || signal?.action) !== "buy") return "";
      return `<small>计划股数参考价（未复权收盘） ${esc(known(signal?.sizing_close ?? order?.sizing_close))}</small>`;
    }

    function renderDailyTimeline(rows, filters = {}) {
      const selected = rows
        .filter(({ signal, order }) => {
          const symbol = order?.symbol || signal?.symbol;
          const side = order?.side || signal?.action;
          const status = order?.status || signal?.status;
          const group =
            status === "executed"
              ? "executed"
              : ["retry_next_trading_day", "pending"].includes(
                    order?.next_action,
                  )
                ? "retry"
                : "unfilled";
          return (
            (!filters.symbol || symbol === filters.symbol) &&
            (!filters.side || side === filters.side) &&
            (!filters.status || group === filters.status) &&
            (!filters.reason || order?.reason === filters.reason) &&
            (!filters.execution_date ||
              order?.execution_date === filters.execution_date)
          );
        })
        .slice(0, 100);
      return `<div class="table-shell"><table class="signal-timeline"><thead><tr><th>信号</th><th>候选 / 触发依据</th><th>计划执行</th><th>成交或未成交</th><th>后续处理</th></tr></thead><tbody>${selected.map(({ signal, order }) => `<tr><td><strong>${esc(enumName(order?.side || signal?.action))}</strong> · ${esc(known(signal?.signal_date || order?.signal_date))}<small>${esc(stockLabel(order?.symbol || signal?.symbol))} · 信号收盘价 ${esc(known(signal?.signal_price ?? order?.signal_price))}</small>${sizingReference(signal, order)}</td><td>资格：${esc(display(signal?.candidate_eligible, "candidate_eligible"))}<small>排名 ${esc(known(signal?.candidate_rank ?? order?.candidate_rank))} · 得分 ${esc(known(signal?.candidate_score ?? order?.candidate_score))}</small><details><summary>触发依据</summary><code>${esc(known(signal?.rule_evidence))}</code></details></td><td>${esc(known(order?.planned_execution_date || signal?.planned_execution_date))}<small>信号确认后最早在该日开盘尝试</small></td><td><strong>${esc(enumName(order?.status || signal?.status))}</strong><small>模拟成交日 ${esc(known(order?.execution_date))} · 开盘参考价 ${esc(known(order?.execution_price))} · 数量 ${esc(known(order?.shares ?? signal?.planned_shares))}</small><small>${order?.reason ? esc(enumName(order.reason)) : !order && signal?.status === "insufficient_cash_or_round_lot" ? "计划数量不足一手，未提交订单" : order?.status === "executed" ? "" : "没有保存未成交原因"}</small></td><td>${esc(order?.next_action ? enumName(order.next_action) : "未记录")}</td></tr>`).join("") || '<tr><td colspan="5">没有符合筛选条件的已保存记录；不推算缺失字段。</td></tr>'}</tbody></table></div><p>当前仅展示匹配结果前 100 条；接口最多读取每类最近 2,000 条，完整数据请下载原 CSV。</p>`;
    }

    function navDayCard(row = {}) {
      const difference =
        finite(row.portfolio_nav) != null && finite(row.benchmark_nav) != null
          ? row.portfolio_nav - row.benchmark_nav
          : null;
      return `<div class="nav-selected-card" aria-live="polite"><div><span>日期</span><strong>${esc(known(row.date))}</strong></div><div><span>策略累计净值</span><strong>${esc(known(row.portfolio_nav))}</strong></div><div><span>基准累计净值</span><strong>${esc(known(row.benchmark_nav))}</strong></div><div><span>两者差值</span><strong>${esc(known(difference))}</strong></div><div><span>账户总资产</span><strong>${esc(amount(row.portfolio_value))}</strong></div><div><span>现金</span><strong>${esc(amount(row.cash))}</strong></div><div><span>持仓市值</span><strong>${esc(amount(row.position_value))}</strong></div><div><span>累计交易成本</span><strong>${esc(amount(row.total_cost))}</strong></div></div>`;
    }

    function dailyResultView(data = {}, spec = {}) {
      const series = Array.isArray(data.series) ? data.series : [];
      const orders = Array.isArray(data.orders) ? data.orders : null;
      const positions = Array.isArray(data.positions) ? data.positions : null;
      const metrics = { ...(data.metrics || {}), ...(data.summary || {}) };
      const diagnostics = data.diagnostics || {};
      const finalNav = series.length ? series[series.length - 1] : {};
      const executed =
        orders?.filter((row) => row.status === "executed") || [];
      const unfilled =
        orders?.filter((row) => row.status !== "executed") || [];
      const finalDate =
        positions?.reduce(
          (latest, row) => (!row.date || latest > row.date ? latest : row.date),
          "",
        ) || null;
      const finalPositions = finalDate
        ? positions
            .filter((row) => row.date === finalDate)
            .map((row) => ({
              ...row,
              asset_ratio:
                finite(finalNav.portfolio_value) > 0 &&
                finite(row.market_value) != null
                  ? row.market_value / finalNav.portfolio_value
                  : null,
            }))
        : [];
      return {
        series,
        executed,
        unfilled,
        finalPositions,
        account: {
          initial_capital: spec.initial_capital,
          final_value: finalNav.portfolio_value ?? metrics.final_value,
          final_cash: finalNav.cash,
          final_position_value: finalNav.position_value,
          total_return: metrics.total_return,
          benchmark_total_return: metrics.benchmark_total_return,
          excess_return: metrics.excess_return,
          max_drawdown: metrics.max_drawdown,
          total_transaction_cost:
            metrics.total_transaction_cost ?? finalNav.total_cost,
          signal_count: metrics.signal_count,
          order_count:
            orders == null ? metrics.order_attempt_count : orders.length,
          buy_execution_count:
            orders == null
              ? null
              : executed.filter((row) => row.side === "buy").length,
          sell_execution_count:
            orders == null
              ? null
              : executed.filter((row) => row.side === "sell").length,
          unfilled_count: orders == null ? null : unfilled.length,
          expired_buy_count:
            orders == null
              ? null
              : unfilled.filter(
                  (row) => row.side === "buy" && row.next_action === "expired",
                ).length,
          pending_exit_count: Array.isArray(diagnostics.open_exit_intents)
            ? diagnostics.open_exit_intents.length
            : metrics.pending_exit_count,
          ending_position_count: Array.isArray(diagnostics.open_positions)
            ? diagnostics.open_positions.length
            : metrics.open_position_count,
        },
      };
    }

    function renderAccountOverview(view) {
      const a = view.account;
      const item = (label, value, help = "") =>
        `<div><dt>${esc(label)}${help}</dt><dd>${esc(value)}</dd></div>`;
      return `<article class="daily-account-summary"><h3>账户结果概览</h3><dl class="center-meta account-grid">${item("初始资金", amount(a.initial_capital))}${item("回测结束总资产", amount(a.final_value))}${item("回测结束现金", amount(a.final_cash))}${item("回测结束日持仓市值", amount(a.final_position_value), termHelp("position_value", ""))}${item("累计收益", percent(a.total_return))}${item("基准收益", percent(a.benchmark_total_return))}${item("超额收益", percent(a.excess_return))}${item("最大回撤", percent(a.max_drawdown), termHelp("max_drawdown", ""))}${item("交易总成本", amount(a.total_transaction_cost), termHelp("transaction_cost", ""))}${item("信号 / 指令", `${known(a.signal_count)} / ${known(a.order_count)}`)}${item("买入 / 卖出成交", `${known(a.buy_execution_count)} / ${known(a.sell_execution_count)}`)}${item("未成交 / 失效买单", `${known(a.unfilled_count)} / ${known(a.expired_buy_count)}`)}${item("期末持仓 / 等待退出", `${known(a.ending_position_count)} / ${known(a.pending_exit_count)}`)}</dl><p>所有金额和数量均来自已保存结果或对已保存订单的确定性计数；缺失字段显示“未记录”。</p></article>`;
    }

    function renderTrustSummary(trust) {
      if (!trust)
        return '<section class="daily-trust"><h3>数据与结果可信度</h3><p>历史运行未保存事实摘要；不会用当前数据补写过去的预检或股票范围。</p></section>';
      const scopeInfo = trust.scope || {},
        preflight = trust.preflight || {},
        drawdown = trust.drawdown_period || {};
      const excluded = scopeInfo.excluded || [];
      const rows = (trust.per_symbol || []).slice(0, 500);
      return `<section class="daily-trust"><h3>数据完整性与研究限制</h3><dl class="center-meta account-grid"><div><dt>冻结范围 / 原股票池</dt><dd>${esc(known(scopeInfo.frozen_count))} 只 · ${esc(known(scopeInfo.source_pool_id || scopeInfo.pool_id))} / ${esc(known(scopeInfo.source_pool_revision || scopeInfo.pool_revision))}</dd></div><div><dt>研究交易日 / 预热起点</dt><dd>${esc(known(trust.effective_trading_days))} 日 / ${esc(known(trust.warmup_start))}</dd></div><div><dt>提交时数据预检</dt><dd>${preflight.checked_at ? `${preflight.ready === true ? "通过" : "未通过"} · ${esc(known(preflight.checked_at))} · 阻断 ${esc(known(preflight.blocker_count))}` : "未记录"}</dd></div><div><dt>基准覆盖</dt><dd>${esc(known(preflight.benchmark?.status))} · ${esc(known(preflight.benchmark?.reason))}</dd></div><div><dt>账户核对</dt><dd>${esc(known(trust.account_audit?.status))} · 异常 ${esc(known(trust.account_audit?.failure_count))}</dd></div><div><dt>信号 / 指令 / 成交 / 未成交</dt><dd>${[trust.signal_count, trust.order_count, trust.executed_count, trust.unfilled_count].map(known).map(esc).join(" / ")}</dd></div><div><dt>交易成本 / 初始资金</dt><dd>${esc(percent(trust.cost_to_initial_capital))}</dd></div><div><dt>参数哈希 / 代码版本</dt><dd>${esc(known(trust.parameter_sha256))} / ${esc(known(trust.git_commit_sha))}</dd></div></dl><details><summary>提交时缺口核验明细（按股票和口径）</summary><div class="table-shell"><table><thead><tr><th>股票</th><th>口径</th><th>已核验停牌</th><th>仍无法核验</th></tr></thead><tbody>${(preflight.gap_checks || []).slice(0, 1000).map((item) => `<tr><td>${esc(stockLabel(item.symbol))}</td><td>${esc(known(item.adjustment))}</td><td>${esc(known(item.counts?.verified_suspension))}</td><td>${esc(known(item.counts?.unverified_gap))}</td></tr>`).join("") || '<tr><td colspan="4">未记录提交时的逐口径缺口信息。</td></tr>'}</tbody></table></div></details><p>${excluded.length ? `本次未包含：${excluded.map((item) => `${esc(item.symbol)}（${esc(item.reason)}）`).join("；")}。原股票的数据问题仍未修复。` : "本次未主动排除问题股票。"}</p><p>${esc(trust.limitation || "静态股票池可能存在幸存者偏差。")}</p><h3>收益与回撤的已保存事实</h3><p>最大回撤区间：${esc(known(drawdown.peak_date))} 至 ${esc(known(drawdown.trough_date))}；幅度 ${esc(percent(drawdown.magnitude))}。区间端点账户快照见下方原始数据；这些持仓不代表造成回撤的因果归因。</p><p>交易总成本 / 期末净收益绝对值：${esc(percent(trust.cost_to_abs_net_gain))}。单笔盈亏和各股票收益贡献当前数据不足，未推算。</p><details><summary>按股票查看已成交金额与成本</summary><div class="table-shell"><table><thead><tr><th>股票</th><th>买入 / 卖出笔数</th><th>买入金额</th><th>卖出金额</th><th>累计成本</th></tr></thead><tbody>${rows.map((r) => `<tr><td>${esc(stockLabel(r.symbol))}</td><td>${esc(known(r.buy_count))} / ${esc(known(r.sell_count))}</td><td>${esc(amount(r.buy_notional))}</td><td>${esc(amount(r.sell_notional))}</td><td>${esc(amount(r.total_cost))}</td></tr>`).join("") || '<tr><td colspan="5">没有已记录成交。</td></tr>'}</tbody></table></div><p>完整事实摘要可下载 trust_summary.json；未成交不计入成交金额。</p></details></section>`;
    }

    function renderExecutedTrades(rows = [], state = {}) {
      const headers = [
        ["信号日", null],
        ["计划执行日", null],
        ["实际成交日", "execution_date"],
        ["股票", "symbol"],
        ["动作", "side"],
        ["数量（股）", "shares"],
        ["信号收盘价", null],
        ["开盘参考价", null],
        ["成交金额", "notional"],
        ["本次交易成本", "cost"],
        ["候选排名 / 得分", null],
        ["状态 / 后续", null],
        ["核对资金与持仓", null],
      ];
      const heading = headers
        .map(
          ([label, key]) =>
            `<th scope="col"${state.sort === key ? ` aria-sort="${state.direction === "asc" ? "ascending" : "descending"}"` : ""}>${key ? `<button type="button" data-execution-sort="${key}" aria-label="按${label}${key === "symbol" ? "代码" : ""}排序">${label} ${state.sort === key ? (state.direction === "asc" ? "↑" : "↓") : "↕"}</button><button type="button" class="execution-filter-trigger" data-execution-filter aria-label="筛选成交记录" aria-controls="center-execution-filter-panel" aria-expanded="false">▾</button>` : label}</th>`,
        )
        .join("");
      const content = rows
        .map(
          (r) =>
            `<tr class="trade-row trade-${r.side === "buy" ? "buy" : r.side === "sell" ? "sell" : "other"}"><td>${esc(known(r.signal_date))}</td><td>${esc(known(r.planned_execution_date))}</td><td>${esc(known(r.execution_date))}</td><td>${esc(stockLabel(r.symbol))}</td><td><span class="trade-side">${esc(enumName(r.side))}</span></td><td>${esc(known(r.shares))}</td><td>${esc(known(r.signal_price))}</td><td>${esc(known(r.execution_price))}</td><td>${esc(amount(r.notional))}</td><td>${esc(amount(r.cost))}</td><td>${esc(known(r.candidate_rank))} / ${esc(known(r.candidate_score))}</td><td>${esc(enumName(r.status))}<small>${esc(r.next_action ? enumName(r.next_action) : "未记录")}</small></td><td><details class="trade-audit"><summary>展开核对</summary><dl><div><dt>成交前 / 后现金</dt><dd>${esc(amount(r.cash_before))} → ${esc(amount(r.cash_after))}</dd></div><div><dt>成交前 / 后持仓</dt><dd>${esc(known(r.position_shares_before))} → ${esc(known(r.position_shares_after))} 股</dd></div><div><dt>佣金</dt><dd>${esc(amount(r.commission_cost))}</dd></div><div><dt>滑点成本</dt><dd>${esc(amount(r.slippage_cost))}</dd></div><div><dt>卖出印花税</dt><dd>${esc(amount(r.stamp_duty_cost))}</dd></div><div><dt>费用合计</dt><dd>${esc(amount(r.cost))}</dd></div><div><dt>关联信号</dt><dd>${esc(known(r.signal_id))}</dd></div></dl><p>成交后现金是完成本次模拟交易并扣除本次费用后的账户现金；开盘参考价仍为未复权口径。</p></details></td></tr>`,
        )
        .join("");
      const total = Number.isInteger(state.total) ? state.total : rows.length;
      const page = state.page || 1,
        pageSize = state.page_size || 50;
      return `<div class="table-shell"><table class="execution-table"><thead><tr>${heading}</tr></thead><tbody>${content || '<tr><td colspan="13">没有符合筛选条件的实际模拟成交；未成交不会放入本表。</td></tr>'}</tbody></table></div><div class="execution-pagination"><span role="status">${state.error ? esc(state.error) : `匹配 ${total} 笔 · 第 ${page} / ${Math.max(1, Math.ceil(total / pageSize))} 页 · 本页 ${rows.length} 笔`}</span><button type="button" data-execution-page="prev" ${page <= 1 ? "disabled" : ""}>上一页</button><button type="button" data-execution-page="next" ${page * pageSize >= total ? "disabled" : ""}>下一页</button><a href="${esc(state.download || "#")}">下载完整 orders.csv</a></div>`;
    }

    function renderFinalPositions(rows) {
      return `<div class="table-shell"><table><thead><tr><th>股票</th><th>数量（股）</th><th>回测结束日估值价格</th><th>回测结束日持仓市值</th><th>占期末总资产</th><th>候选排名 / 得分</th><th>等待退出</th></tr></thead><tbody>${rows.map((r) => `<tr><td>${esc(stockLabel(r.symbol))}</td><td>${esc(known(r.shares))}</td><td>${esc(known(r.price))}</td><td>${esc(amount(r.market_value))}</td><td>${esc(percent(r.asset_ratio))}</td><td>${esc(known(r.candidate_rank))} / ${esc(known(r.candidate_score))}</td><td>${r.pending_exit === true ? "是" : r.pending_exit === false ? "否" : "未记录"}</td></tr>`).join("") || '<tr><td colspan="7">没有已保存的回测结束日持仓。</td></tr>'}</tbody></table></div>`;
    }

    function renderUnfilledOrders(rows) {
      return `<div class="table-shell"><table><thead><tr><th>股票</th><th>动作</th><th>信号日</th><th>计划执行日</th><th>计划/记录数量</th><th>未成交原因</th><th>指令状态</th><th>是否失效</th><th>是否重试</th><th>后续处理</th></tr></thead><tbody>${rows.slice(0, 100).map((r) => `<tr><td>${esc(stockLabel(r.symbol))}</td><td>${esc(enumName(r.side))}</td><td>${esc(known(r.signal_date))}</td><td>${esc(known(r.planned_execution_date))}</td><td>${esc(known(r.shares))}</td><td>${esc(r.reason ? enumName(r.reason) : "未记录")}</td><td>${esc(enumName(r.status))}</td><td>${r.next_action === "expired" ? "是" : "否"}</td><td>${r.next_action === "retry_next_trading_day" ? "是" : "否"}</td><td>${esc(r.next_action ? enumName(r.next_action) : "未记录")}</td></tr>`).join("") || '<tr><td colspan="10">没有未成交或等待重试的已保存指令。</td></tr>'}</tbody></table></div><p>未成交不是“成交数量为 0”的真实交易；原因和后续处理直接读取保存记录。</p>`;
    }

    function renderDailyAccounts(rows) {
      const selected = rows.slice(-200);
      return `<div class="table-shell"><table><thead><tr><th>日期</th><th>现金</th><th>持仓市值</th><th>账户总资产</th><th>策略累计净值</th><th>基准累计净值</th><th>累计交易成本</th></tr></thead><tbody>${selected.map((r) => `<tr><td>${esc(known(r.date))}</td><td>${esc(amount(r.cash))}</td><td>${esc(amount(r.position_value))}</td><td>${esc(amount(r.portfolio_value))}</td><td>${esc(known(r.portfolio_nav))}</td><td>${esc(known(r.benchmark_nav))}</td><td>${esc(amount(r.total_cost))}</td></tr>`).join("")}</tbody></table></div><p>页面最多展示已返回序列的最后 200 条；完整每日记录请下载 daily_nav.csv 或 Excel。</p>`;
    }

    function renderAuditSummary(summary = {}, rows = []) {
      const failures = Array.isArray(summary.failures)
        ? summary.failures
        : rows.filter((row) => row.status === "failed");
      const status =
        summary.status === "passed"
          ? "核对通过"
          : summary.status === "warning"
            ? "完成但有差异"
            : "历史运行未记录";
      return `<article class="audit-summary ${esc(summary.status || "unknown")}"><h3>账户审计状态：${esc(status)}</h3><dl class="center-meta account-grid"><div><dt>已核对交易日</dt><dd>${esc(known(summary.checked_dates))}</dd></div><div><dt>核对项</dt><dd>${esc(known(summary.check_count))}</dd></div><div><dt>异常项</dt><dd>${esc(known(summary.failure_count))}</dd></div><div><dt>金额容差</dt><dd>绝对 ${esc(known(summary.absolute_tolerance))}；相对 ${esc(known(summary.relative_tolerance))}</dd></div></dl><p>${esc(summary.notice || "旧运行没有账户审计产物；不根据最终结果倒推。")}</p>${failures.length ? `<div class="table-shell"><table><thead><tr><th>日期</th><th>检查项</th><th>期望</th><th>实际</th><th>差异</th><th>容差</th></tr></thead><tbody>${failures.slice(0, 100).map((r) => `<tr><td>${esc(known(r.date))}</td><td>${esc(known(r.check))}</td><td>${esc(known(r.expected_value))}</td><td>${esc(known(r.actual_value))}</td><td>${esc(known(r.difference))}</td><td>${esc(known(r.tolerance))}</td></tr>`).join("")}</tbody></table></div>` : ""}</article>`;
    }

    function renderReproducibility(info = {}) {
      const items = [
        ["运行 ID", info.run_id],
        ["参数 SHA-256", info.parameter_sha256],
        [
          "股票池 / revision",
          info.stock_pool_id
            ? `${info.stock_pool_id} / ${known(info.stock_pool_revision)}`
            : null,
        ],
        [
          "冻结范围",
          info.frozen_symbols_sha256
            ? `${info.frozen_symbol_count} 只 · ${info.frozen_symbols_sha256}`
            : null,
        ],
        [
          "研究区间",
          info.research_start_date
            ? `${info.research_start_date} → ${known(info.research_end_date)}`
            : null,
        ],
        ["技术指标预热起点", info.technical_warmup_start],
        [
          "基准 / 信号复权",
          info.benchmark_symbol
            ? `${info.benchmark_symbol} / ${known(info.signal_adjustment)}`
            : null,
        ],
        ["输入读取时间", info.input_read_at],
        [
          "应用 / Git",
          info.application_version
            ? `${info.application_version} / ${known(info.git_commit_sha)}`
            : null,
        ],
        [
          "Schema / 时区",
          info.schema_version == null
            ? null
            : `${info.schema_version} / ${known(info.timezone)}`,
        ],
        ["执行规则版本", info.execution_rule_version],
        ["报告模板版本", info.report_template_version],
      ];
      return `<details class="reproducibility"><summary>运行可复现信息</summary><dl class="center-meta">${items.map(([label, value]) => `<div><dt>${esc(label)}</dt><dd>${esc(known(value))}</dd></div>`).join("")}</dl><p>${esc(info.limitation || "历史运行缺少的来源字段显示为未记录，不按当前环境补写。")}</p></details>`;
    }

    function priceFieldName(key) {
      if (/^bb_/.test(key))
        return key
          .replace("bb_upper_", "布林上轨 ")
          .replace("bb_middle_", "布林中轨 ")
          .replace("bb_lower_", "布林下轨 ");
      if (/^(rsi|atr)_/.test(key)) return key.toUpperCase().replace("_", " ");
      if (key === "macd") return "MACD DIF";
      if (key === "macd_signal") return "MACD DEA";
      if (key === "macd_hist") return "MACD DIF−DEA";
      return key === "signal_close" ? "信号口径收盘价" : `MA(${key.slice(3)})`;
    }

    function priceChartData(payload, filter = "all") {
      const series = payload.series || [];
      const keys = [...new Set(series.flatMap((row) => Object.keys(row)))].filter(
        (key) =>
          key === "signal_close" ||
          /^(ma_\d+|bb_(upper|middle|lower)_\d+)$/.test(key),
      );
      const colors = ["#24523b", "#a16b19", "#356f9a", "#8c5394", "#a34f48"];
      const lines = keys.map((key, i) => ({
        key,
        label: priceFieldName(key),
        color: colors[i % colors.length],
      }));
      const dates = payload.date_index?.length
        ? payload.date_index
        : series.map((row) => row.date);
      const saved = new Map(series.map((row) => [row.date, row]));
      const missing = new Map(
        keys.map((key) => [key, new Set(payload.missing_dates?.[key])]),
      );
      const rows = dates.map((date) => {
        const row = { ...saved.get(date), date };
        for (const key of missing.keys())
          if (missing.get(key).has(date)) row[key] = null;
        return row;
      });
      const markers = [];
      function add(date, text, color, shape) {
        if (date)
          markers.push({
            date: date.slice(0, 10),
            text,
            color,
            shape,
            position: "inBar",
          });
      }
      if (filter !== "executed")
        for (const signal of payload.signals || []) {
          const sell = signal.action === "sell";
          add(
            signal.signal_date,
            sell ? "卖出信号" : "买入信号",
            sell ? "#b34c40" : "#24523b",
            sell ? "arrowDown" : "arrowUp",
          );
        }
      for (const order of payload.orders || []) {
        if (filter === "all")
          add(order.planned_execution_date, "计划", "#98721b", "square");
        if (filter === "signals") continue;
        if (order.status === "executed")
          add(order.execution_date, "成交", "#356f9a", "circle");
        else if (filter === "all")
          add(order.execution_date, "受限", "#b34c40", "square");
      }
      return { rows, lines, markers };
    }

    function renderPriceDayPreview(day = {}) {
      const price = day.price || {};
      const keys = Object.keys(price).filter(
        (key) =>
          key === "signal_close" ||
          /^(ma_\d+|bb_(upper|middle|lower)_\d+)$/.test(key),
      );
      const signals = day.signals || [],
        orders = day.orders || [];
      const actual = orders.filter(
        (row) => String(row.execution_date || "").slice(0, 10) === day.date,
      );
      const planned = orders.filter(
        (row) =>
          String(row.planned_execution_date || "").slice(0, 10) === day.date,
      );
      return `<strong>${esc(known(day.date))} · ${esc(known(day.symbol))}</strong><p>${signals.length ? `当天产生 ${signals.length} 条新信号` : "当天没有保存的新买卖信号"}；${actual.length ? `有 ${actual.length} 笔指令实际尝试或成交` : planned.length ? `有 ${planned.length} 笔计划执行的指令` : "没有保存的执行事件"}。</p><dl>${keys.map((key) => `<div><dt>${esc(priceFieldName(key))}</dt><dd>${esc(known(price[key]))}</dd></div>`).join("") || "<div><dt>信号价格</dt><dd>当天无记录</dd></div>"}</dl><button type="button" data-price-open-day>查看完整详情</button>`;
    }

    function renderSavedRuleEvidence(value) {
      try {
        const rules = JSON.parse(value);
        if (Array.isArray(rules))
          return `<ul class="price-day-events">${rules.map((item) => `<li><strong>${esc(ruleText(item.rule))}</strong>：${item.matched === true ? "已满足" : item.matched === false ? "未满足" : "匹配状态未记录"}<p>已保存的指标：${Object.entries(item.values || {}).map(([key, number]) => `${esc(key)} ${esc(known(number))}`).join("；") || "未记录"}</p></li>`).join("")}</ul>`;
      } catch (_) {
        /* Older runs may store plain evidence codes. */
      }
      return value == null || value === ""
        ? "未记录"
        : `<code>${esc(value)}</code>（暂无中文说明）`;
    }

    function renderPriceDayDetail(day = {}) {
      const price = day.price || {},
        signals = day.signals || [],
        orders = day.orders || [];
      const keys = Object.keys(price).filter(
        (key) =>
          key === "signal_close" ||
          /^(ma_\d+|bb_(upper|middle|lower)_\d+)$/.test(key),
      );
      const signalItems = signals
        .map(
          (row) =>
            `<li><strong>${esc(enumName(row.action))}信号</strong>${sizingReference(row, null)}<p>信号收盘价：${esc(known(row.signal_price))}；候选排名 / 得分：${esc(known(row.candidate_rank))} / ${esc(known(row.candidate_score))}；计划执行日：${esc(known(row.planned_execution_date))}</p><details><summary>查看保存的触发依据</summary>${renderSavedRuleEvidence(row.rule_evidence)}</details></li>`,
        )
        .join("");
      const orderItems = orders
        .map((row) => {
          const planned =
            String(row.planned_execution_date || "").slice(0, 10) === day.date;
          const attempted =
            String(row.execution_date || "").slice(0, 10) === day.date;
          const executed = attempted && row.status === "executed";
          const stage = `${planned ? "当日计划执行" : ""}${planned && attempted ? " · " : ""}${attempted ? (executed ? "当日实际成交" : "当日尝试但未成交") : ""}`;
          const audit = executed
            ? `<details><summary>核对这笔成交的资金与持仓</summary><dl><div><dt>成交金额</dt><dd>${esc(amount(row.notional))}</dd></div><div><dt>本次交易成本</dt><dd>${esc(amount(row.cost))}</dd></div><div><dt>成交前 / 后现金</dt><dd>${esc(amount(row.cash_before))} → ${esc(amount(row.cash_after))}</dd></div><div><dt>成交前 / 后持仓（股）</dt><dd>${esc(known(row.position_shares_before))} → ${esc(known(row.position_shares_after))}</dd></div><div><dt>佣金 / 滑点 / 卖出印花税</dt><dd>${[row.commission_cost, row.slippage_cost, row.stamp_duty_cost].map(amount).map(esc).join(" / ")}</dd></div></dl></details>`
            : "";
          return `<li><strong>${esc(enumName(row.side))} · ${esc(stage || "保存的指令")}</strong><p>关联信号日：${esc(known(row.signal_date))}；计划执行日：${esc(known(row.planned_execution_date))}；实际尝试/成交日：${esc(known(row.execution_date))}</p><p>保存的指令状态：${esc(enumName(row.status))}；${attempted ? `本次尝试数量：${esc(known(row.shares))} 股；不复权开盘参考价：${esc(known(row.execution_price))}` : "当天尚无实际尝试记录"}</p>${executed ? audit : attempted ? `<p>未成交原因：${esc(row.reason ? enumName(row.reason) : "未记录")}；后续处理：${esc(row.next_action ? enumName(row.next_action) : "未记录")}</p>` : "<p>这是计划日期，最终执行状态请查看实际尝试日。</p>"}</li>`;
        })
        .join("");
      const account = day.account;
      return `<div class="price-day-detail-heading"><div><p class="eyebrow">已保存的逐日记录</p><h3>${esc(known(day.date))} · ${esc(stockLabel(day.symbol))}</h3></div><button type="button" data-price-close-day aria-label="关闭当天详情">关闭</button></div><p>价格和 MA 为信号所用复权口径。指令中的 execution_price 是不复权开盘参考价，不绘制到价格轴。</p><section><h4>当天价格和均线</h4><dl class="center-meta">${keys.map((key) => `<div><dt>${esc(priceFieldName(key))}</dt><dd>${esc(known(price[key]))}</dd></div>`).join("") || "<div><dt>信号价格</dt><dd>当天无记录</dd></div>"}</dl></section><section><h4>收盘后确认的信号（${signals.length}）</h4><ul class="price-day-events">${signalItems || "<li>当天没有保存的新买卖信号。</li>"}</ul></section><section><h4>计划、尝试与成交（${orders.length} 笔指令）</h4><ul class="price-day-events">${orderItems || "<li>当天没有保存的计划或执行指令。</li>"}</ul></section>${account ? `<details><summary>查看整个账户的当日快照</summary><dl class="center-meta"><div><dt>现金</dt><dd>${esc(amount(account.cash))}</dd></div><div><dt>持仓市值</dt><dd>${esc(amount(account.position_value))}</dd></div><div><dt>账户总资产</dt><dd>${esc(amount(account.portfolio_value))}</dd></div><div><dt>累计交易成本</dt><dd>${esc(amount(account.total_cost))}</dd></div></dl><p>这是整个账户的保存结果，不代表该股票的单笔盈亏。</p></details>` : "<p>当天账户快照未记录。</p>"}${day.truncated ? '<p class="page-notice">当日事件超过有界预览上限，请下载原始 CSV 核对完整记录。</p>' : ""}`;
    }

    function nearestPriceDateIndex(dates, requested) {
      if (!dates.length) return -1;
      const target = Date.parse(requested + "T00:00:00Z");
      if (!Number.isFinite(target)) return -1;
      let low = 0,
        high = dates.length;
      while (low < high) {
        const mid = Math.floor((low + high) / 2);
        if (dates[mid] < requested) low = mid + 1;
        else high = mid;
      }
      if (low === 0) return 0;
      if (low === dates.length) return dates.length - 1;
      return target - Date.parse(dates[low - 1] + "T00:00:00Z") <=
        Date.parse(dates[low] + "T00:00:00Z") - target
        ? low - 1
        : low;
    }

    function resultSections(result) {
      const sectionLabels = {
        metrics: "组合回测指标",
        summary: "研究结果摘要",
        pooled_summary: "合并事件窗口统计",
        candidate_count: "候选数量",
        selected_count: "入选数量",
        windows: "事件窗口",
        events: "事件样本",
        samples: "样本明细",
        status: "状态",
        warning: "原运行风险提示",
        missing_statistics: "缺失统计量",
        diagnostics: "诊断与风险提示",
      };
      return Object.entries(result)
        .map(([k, v]) => {
          const heading = sectionLabels[k] || catalog.fields[k] || k;
          const content = `<h3>${esc(heading)}</h3>${renderValue(v)}`;
          return [
            "metrics",
            "summary",
            "pooled_summary",
            "candidate_count",
            "selected_count",
            "warning",
            "missing_statistics",
          ].includes(k)
            ? `<article>${content}</article>`
            : `<details><summary>${esc(heading)}</summary>${renderValue(v)}</details>`;
        })
        .join("");
    }

    function dataPlanExecutionSummary(plan = {}) {
      if (plan.execution_summary) return plan.execution_summary;
      const summary = {
        total: 0,
        published: 0,
        verified: 0,
        failed: 0,
        pending: 0,
        retryable: 0,
        unknown: 0,
      };
      for (const item of plan.items || []) {
        summary.total++;
        const status = item.status || "pending";
        if (["published", "verified", "failed"].includes(status))
          summary[status]++;
        else if (["pending", "planned", "fetching"].includes(status))
          summary.pending++;
        else summary.unknown++;
        if (["failed", "pending", "planned", "fetching"].includes(status))
          summary.retryable++;
      }
      return summary;
    }

    function dataPlanOutcome(plan = {}) {
      if (plan.outcome) return plan.outcome;
      const summary = dataPlanExecutionSummary(plan);
      if (["queued", "running"].includes(plan.task?.status))
        return plan.task.status;
      if (plan.task?.status === "failed")
        return summary.failed
          ? "download_failed"
          : summary.retryable
            ? "interrupted"
            : "unknown";
      if (plan.task?.status === "succeeded" || plan.status === "succeeded")
        return plan.report?.complete ? "ready" : "completed_with_gaps";
      return "planned";
    }

    function dataPlanOutcomeNotice(plan = {}) {
      const outcome = dataPlanOutcome(plan),
        summary = dataPlanExecutionSummary(plan);
      const counts = `同步完成 ${summary.published || 0} 项、验证完成 ${summary.verified || 0} 项、失败 ${summary.failed || 0} 项、待处理 ${summary.pending || 0} 项${summary.unknown ? `、未知 ${summary.unknown} 项` : ""}`;
      if (outcome === "ready")
        return `<p class="positive"><strong>补齐完成，数据检查通过。</strong> ${esc(counts)}；策略仍需单独确认运行。</p>`;
      if (outcome === "verification_required")
        return `<p class="page-notice"><strong>行情已经发布，当前只需核验无行情日期。</strong> 没有需要重复下载的行情分区。请明确确认“核验缺失日期”；该操作只查询停牌或交易状态证据，不生成K线，也不运行回测。</p>`;
      if (outcome === "blocked_unresolved")
        return `<p class="negative"><strong>行情同步已完成，但核验发现仍有阻断项。</strong> 请查看真实行情缺失或交易日历冲突；重复下载相同行情通常无法解决。</p>`;
      if (outcome === "completed_with_gaps") {
        const financialGaps = (plan.report?.checks || []).filter(
          (check) =>
            check.dataset === "financial_metric" && check.satisfied !== true,
        );
        const excluded =
          plan.input?.parameters?.missing_policy === "exclude" &&
          financialGaps.length
            ? "当前策略会排除缺失历史时点，不会填零；是否可运行仍由最新预检决定。"
            : "是否可运行仍由最新预检决定。";
        return `<p class="page-notice"><strong>同步已完成，但最终检查仍有数据缺口。</strong> ${esc(counts)}。这不是行情、公告接口或后台同步失败；重复下载相同范围通常无法解决。${esc(excluded)}请重新检查本地数据、查看受影响日期，或返回修改策略。</p>`;
      }
      if (["download_failed", "interrupted"].includes(outcome))
        return `<p class="negative"><strong>${outcome === "download_failed" ? "存在真实同步失败" : "补齐任务被中断"}。</strong> ${esc(counts)}。仅 ${esc(summary.retryable || 0)} 个失败或未处理项可重试；已发布或已验证项目不会重新下载。</p>`;
      return `<p class="page-notice">${esc(counts)}。${outcome === "unknown" ? "无法可靠判断该历史计划的执行结果，请查看原错误和检查明细。" : "尚未开始下载。"}</p>`;
    }

    function gapVerificationActive(plan = {}) {
      return (plan.gap_verification?.tasks || []).some((task) =>
        ["queued", "running"].includes(task.status),
      );
    }

    function officialEvidenceUrl(value) {
      try {
        const parsed = new URL(String(value || ""));
        return parsed.protocol === "https:" &&
          ["www.cninfo.com.cn", "static.cninfo.com.cn"].includes(
            parsed.hostname,
          )
          ? parsed.href
          : "";
      } catch (_) {
        return "";
      }
    }

    function renderOfficialGapEvidence(item = {}) {
      const evidence = item.evidence;
      if (!evidence || evidence.source_type !== "official_announcement_chain")
        return "";
      const ids = Array.isArray(evidence.announcement_ids)
        ? evidence.announcement_ids
        : [];
      const titlesList = Array.isArray(evidence.announcement_titles)
        ? evidence.announcement_titles
        : [];
      const urls = Array.isArray(evidence.attachment_urls)
        ? evidence.attachment_urls
        : [];
      const announcements = ids
        .map((identity, index) => {
          const label = titlesList[index]
            ? `${identity} · ${titlesList[index]}`
            : identity;
          const url = officialEvidenceUrl(urls[index]);
          return url
            ? `<li><a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a></li>`
            : `<li>${esc(label)}</li>`;
        })
        .join("");
      return `<details class="official-gap-evidence"><summary>查看官方公告证据链</summary><p>开始停牌：${esc(known(evidence.suspension_start))}；复牌交易日：${esc(known(evidence.resume_date))}（复牌日不计入停牌区间）；覆盖 ${esc(known(evidence.covered_dates?.length))} 个待核验交易日。</p><p>来源：${esc(known(evidence.source))}；解析规则：${esc(known(evidence.parser_version))}；核验时间：${esc(known(evidence.verified_at))}。</p>${announcements ? `<ul>${announcements}</ul>` : `<p>公告身份：未记录。</p>`}</details>`;
    }

    function renderGapEvidenceAttempts(item = {}) {
      const attempts = Array.isArray(item.evidence_attempts)
        ? item.evidence_attempts
        : [];
      if (!attempts.length) return "";
      const rows = attempts
        .map(
          (attempt) =>
            `<li>${esc(known(attempt.source))} · ${esc(attempt.status === "completed" ? "查询完成" : attempt.status === "failed" ? "查询失败" : `${known(attempt.status)}（暂无中文说明）`)}${attempt.error ? ` · ${esc(attempt.error)}` : ""}</li>`,
        )
        .join("");
      return `<details class="gap-evidence-attempts"><summary>查看已尝试的证据来源</summary><ul>${rows}</ul></details>`;
    }

    function renderGapVerification(plan = {}) {
      const state = plan.gap_verification || {};
      const targets = Array.isArray(state.targets) ? state.targets : [];
      if (!targets.length && !state.tasks?.length) return "";
      const gapLabels = {
        verified_suspension: "已核验停牌",
        missing_bar: "真实行情缺失",
        calendar_mismatch: "交易日历冲突",
        unverified_gap: "暂时无法核验",
      };
      const targetRows = targets
        .map((target) => {
          const counts = target.classification_counts || {};
          const details = (target.details || [])
            .map(
              (item) =>
                `<li>${esc(item.date)} · ${esc(gapLabels[item.classification] || `${item.classification}（暂无中文说明）`)} · ${esc((item.adjustments || []).join("/") || "口径未记录")} · ${esc(item.reason || "原因未记录")} · 证据：${esc(item.source || "未记录")}${item.checked_at ? ` · 核验时间：${esc(item.checked_at)}` : ""}${renderOfficialGapEvidence(item)}${renderGapEvidenceAttempts(item)}</li>`,
            )
            .join("");
          const advice =
            (counts.missing_bar || 0) > 0
              ? "存在应有但本地缺少的行情，继续阻断；需另行明确确认精确补齐，不能把它猜成停牌。"
              : (counts.calendar_mismatch || 0) > 0
                ? "存在交易日历冲突，继续阻断；不能通过重复下载股票行情解决。"
                : (counts.unverified_gap || target.unverified_count || 0) > 0
                  ? "仍需查询停牌或交易状态证据；重复下载已发布行情通常无法解决。"
                  : "缺少K线的日期均已有停牌证据，不生成虚假行情；是否可运行仍由最新预检决定。";
          const classificationText = `已核验停牌 ${known(counts.verified_suspension)}、真实行情缺失 ${known(counts.missing_bar)}、交易日历冲突 ${known(counts.calendar_mismatch)}、暂时无法核验 ${known(counts.unverified_gap ?? target.unverified_count)}`;
          const evidence = `最近证据：${(target.evidence_sources || []).length ? target.evidence_sources.map(known).join("、") : "未记录"}；最近核验：${known(target.last_checked_at)}`;
          return `<article class="gap-verification-target"><h5>${esc(target.symbol || target.security_id)}</h5><p>${esc((target.adjustments || []).join("/") || "口径未记录")}：共 ${esc(known(Object.values(counts).reduce((sum, value) => sum + (Number(value) || 0), 0) || target.unverified_count))} 个无行情日期；范围 ${esc(known(target.required_start))} 至 ${esc(known(target.required_end))}。</p><p>${esc(classificationText)}；阻断 ${esc(known(target.blocking_count))} 个。${esc(evidence)}</p><p>${esc(advice)}</p>${details ? `<details><summary>查看前20个缺失日期、分类与证据</summary><ul>${details}</ul>${target.details_truncated ? `<p>另有 ${esc(target.details_truncated)} 条未在本页显示。</p>` : ""}</details>` : ""}</article>`;
        })
        .join("");
      const taskRows = (state.tasks || [])
        .map(
          (task) =>
            `<li><code>${esc(task.task_id)}</code> · ${esc(enumName(task.status))} · ${esc(known(task.progress))}% · ${esc(task.error || task.message || "等待更新")}</li>`,
        )
        .join("");
      const summary = `共 ${known(state.total_dates)} 个无行情日期：已核验停牌 ${known(state.verified_suspension)}、真实行情缺失 ${known(state.missing_bar)}、交易日历冲突 ${known(state.calendar_mismatch)}、暂时无法核验 ${known(state.unverified_gap)}。`;
      const notice = state.missing_bar
        ? "核验发现应有但本地缺少的行情，当前继续阻断。需要另行明确确认精确补齐，不能把它解释为停牌。"
        : state.calendar_mismatch
          ? "核验发现交易日历冲突，当前继续阻断。重复下载股票行情不能解决日历问题。"
          : state.unverified_gap
            ? "行情已经发布，但这些日期还不能确认是停牌还是漏数。核验只查询停牌或交易状态证据，不生成K线、不修改价格、不重复下载已发布行情，也不运行回测。"
            : state.verified_suspension
              ? "缺少K线的日期已经取得停牌证据；系统没有生成虚假行情。是否可以运行仍由最新预检决定。"
              : "当前没有需要联网核验的未知交易日缺口。";
      const readiness = state.current_readiness
        ? `最新只读预检：${state.current_readiness.ready === true ? "通过" : "仍阻断"}；检查时间 ${known(state.current_readiness.checked_at)}；阻断 ${known(state.current_readiness.blocker_count)} 项、提示 ${known(state.current_readiness.warning_count)} 项。`
        : "最新只读预检：未记录。";
      return `<section class="gap-verification-panel" aria-label="交易日缺口核验"><h4>交易日缺口核验</h4><p><strong>${esc(summary)}</strong></p><p>${esc(notice)}</p><p>${esc(readiness)}</p>${targetRows}${taskRows ? `<details><summary>查看核验任务</summary><ul>${taskRows}</ul></details>` : ""}</section>`;
    }

    function renderDataPlan(plan = {}) {
      const task = plan.task;
      const outcome = dataPlanOutcome(plan);
      const outcomeLabels = {
        ready: "当前数据检查通过",
        verification_required: "行情已同步，等待核验证据",
        blocked_unresolved: "同步完成但仍有分类阻断",
        completed_with_gaps: "同步完成但仍有数据缺口",
        download_failed: "数据同步失败",
        interrupted: "任务中断",
        queued: "等待执行",
        running: "正在执行",
        planned: "尚未执行",
        unknown: "结果未知",
      };
      const taskStatusLabels = {
        queued: "等待执行",
        running: "正在执行",
        succeeded: "执行完成",
        failed: "执行结束（存在问题）",
      };
      const itemRows = (plan.items || [])
        .map(
          (item) =>
            `<tr><td>${esc(item.symbol || "共享")}</td><td>${esc(enumName(item.dataset))}</td><td>${esc(item.adjustment ? enumName(item.adjustment, "adjustment") : "不适用")}</td><td>${esc(known(item.start_date))} 至 ${esc(known(item.end_date))}</td><td>${esc(known(item.estimated_partitions))}</td><td>${esc(enumName(item.status))}<small>${esc(item.attempts?.at?.(-1)?.error || item.reason || "")}</small></td></tr>`,
        )
        .join("");
      const progress =
        task && ["succeeded", "failed"].includes(task.status)
          ? 100
          : task?.progress;
      const taskText = task
        ? `${taskStatusLabels[task.status] || `${task.status}（暂无中文说明）`} · ${known(progress)}% · ${task.message || task.error || "等待更新"}`
        : "尚未确认：不会联网或下载";
      const historical = plan.report
        ? `<section class="data-plan-final-report" aria-label="计划保存的历史预检快照"><h4>计划保存的历史预检快照</h4><p>这是该计划创建或补齐任务结束时保存的检查快照，不代表当前页面参数的最新结果。</p><p class="muted" data-plan-snapshot-identity>打开当前页面后核对参数身份。</p><dl class="center-meta"><div><dt>检查时间</dt><dd>${esc(known(plan.report.checked_at))}</dd></div><div><dt>当时参数哈希</dt><dd><code>${esc(known(plan.input_sha256))}</code></dd></div><div><dt>阻断数量</dt><dd>${esc(known((plan.report.blockers || []).length))}</dd></div><div><dt>受影响股票</dt><dd>${esc((plan.report.affected_symbols || []).join("、") || "无")}</dd></div></dl><button type="button" data-plan-report-toggle>按需查看完整历史快照</button><div data-plan-report-target hidden></div></section>`
        : "";
      const emptyItems =
        outcome === "verification_required"
          ? "行情分区已发布，没有需要下载的项目；当前等待明确确认核验缺失日期。"
          : "没有可自动补齐项目；请查看预检中的不可补齐原因。";
      return `${dataPlanOutcomeNotice(plan)}<dl class="center-meta"><div><dt>计划 ID</dt><dd><code>${esc(plan.plan_id || "未记录")}</code></dd></div><div><dt>版本 / 参数哈希</dt><dd>${esc(known(plan.version))} / <code>${esc(known(plan.input_sha256))}</code></dd></div><div><dt>冻结范围</dt><dd>${esc(known(plan.input?.symbols_sha256))} · ${esc(plan.input?.resolved_symbols?.length ?? "未知")} 只</dd></div><div><dt>处理结果</dt><dd>${esc(outcomeLabels[outcome] || `${outcome}（暂无中文说明）`)}</dd></div><div><dt>计划状态</dt><dd>${esc(enumName(plan.status))}</dd></div><div><dt>后台任务</dt><dd>${esc(taskText)}</dd></div></dl><p>${esc(plan.network_notice || "只有明确确认后才会访问公网；不会运行策略。")}</p><div class="table-shell"><table><thead><tr><th>股票</th><th>数据集</th><th>口径</th><th>日期范围</th><th>预计分区</th><th>状态 / 原因</th></tr></thead><tbody>${itemRows || `<tr><td colspan="6">${esc(emptyItems)}</td></tr>`}</tbody></table></div>${renderGapVerification(plan)}${historical}`;
    }

    return {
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
    };
  }

  root.RunCenterModules = root.RunCenterModules || {};
  root.RunCenterModules.createRunCenterViews = createRunCenterViews;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = { createRunCenterViews };
  }
})(typeof globalThis !== "undefined" ? globalThis : this);
