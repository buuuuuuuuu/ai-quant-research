/* Pure formatting, localization, escaping, and term-help helpers for RunCenterUI. */
(function (root) {
  function createRunCenterFormat({ catalog, getDisplayNames }) {
    const esc = (v) =>
      String(v ?? "").replace(
        /[&<>"']/g,
        (c) =>
          ({
            "&": "&amp;",
            "<": "&lt;",
            ">": "&gt;",
            '"': "&quot;",
            "'": "&#39;",
          })[c],
      );
    const known = (v) =>
      v === null || v === undefined || v === "" ? "未记录" : String(v);
    const labels = {
      queued: "等待执行",
      running: "运行中",
      succeeded: "成功",
      failed: "失败",
      cancelled: "已取消",
      partial: "部分成功",
      unknown: "未知",
    };
    const finite = (value) =>
      typeof value === "number" && Number.isFinite(value) ? value : null;
    const amount = (value) => {
      const number = finite(value);
      if (number == null) return "未记录";
      if (number !== 0 && Math.abs(number) < 0.005)
        return (
          (Math.abs(number) >= 0.0000005
            ? number.toLocaleString("zh-CN", {
                minimumFractionDigits: 6,
                maximumFractionDigits: 6,
              })
            : number.toExponential(3)) + " 元"
        );
      return (
        number.toLocaleString("zh-CN", {
          minimumFractionDigits: 2,
          maximumFractionDigits: 2,
        }) + " 元"
      );
    };
    const stockLabel = (symbol) => {
      const code = known(symbol);
      const displayNames = getDisplayNames ? getDisplayNames() : {};
      const name = displayNames[code];
      return name ? `${name}（${code}）` : `${code}（名称未记录）`;
    };
    const percent = (value) =>
      finite(value) == null ? "未记录" : (Number(value) * 100).toFixed(2) + "%";

    function factorName(code) {
      if (["composite", "composite_score"].includes(code)) return "多因子组合";
      if (String(code).startsWith("composite:"))
        return (
          "多因子组合：" + code.slice(10).split("+").map(factorName).join(" + ")
        );
      if (/^return_\d+$/.test(String(code)))
        return `${String(code).slice(7)} 日涨跌幅（${code}）`;
      if (/^ma_deviation_\d+$/.test(String(code)))
        return `收盘价相对 MA(${String(code).slice(13)}) 偏离率（${code}）`;
      return catalog.factors[code]
        ? `${catalog.factors[code]}（${code}）`
        : `暂无中文名称（${code}）`;
    }
    function enumName(value, key) {
      if (value === "none" && key === "adjustment") return "不复权（none）";
      return catalog.enums[value]
        ? `${catalog.enums[value]}（${value}）`
        : `${String(value)}（暂无中文说明）`;
    }
    function strategyName(value) {
      const p = String(value).split("|");
      return p.length === 4 &&
        p[1].startsWith("top=") &&
        p[3].startsWith("commission=")
        ? `${factorName(p[0])} · 持仓 ${p[1].slice(4)} 只 · ${enumName(p[2])} · 佣金 ${p[3].slice(11)} bp`
        : `未识别策略（${value}）`;
    }
    function display(value, key) {
      if (value == null || value === "") return "未记录";
      if (
        [
          "initial_capital",
          "final_value",
          "portfolio_value",
          "cash",
          "position_value",
          "market_value",
          "notional",
          "cost",
          "total_cost",
          "total_transaction_cost",
          "commission_cost",
          "slippage_cost",
          "stamp_duty_cost",
          "cash_before",
          "cash_after",
          "buy_notional",
          "sell_notional",
        ].includes(key) &&
        typeof value === "number"
      )
        return amount(value);
      if (key === "month" && typeof value === "string") return value;
      if (
        typeof value === "number" &&
        [
          "horizon",
          "sample_count",
          "periods",
          "mean_rank_ic",
          "sortino_ratio",
          "calmar_ratio",
        ].includes(key)
      ) {
        return Number.isFinite(value)
          ? value.toLocaleString("zh-CN", { maximumFractionDigits: 4 })
          : "未记录";
      }
      const analyticsPercent = [
        "top_minus_bottom",
        "mean_top_turnover",
        "strategy_return",
        "benchmark_return",
        "daily_win_rate",
      ];
      if (
        (catalog.percent_fields?.includes(key) ||
          analyticsPercent.includes(key)) &&
        typeof value === "number"
      )
        return Number.isFinite(value)
          ? (value * 100).toFixed(2) + "%"
          : "未记录";
      if (["factor", "code"].includes(key)) return factorName(value);
      if (["strategy", "selected_strategy"].includes(key))
        return strategyName(value);
      if (typeof value === "boolean") return value ? "是" : "否";
      if (typeof value === "object") return JSON.stringify(value);
      return enumName(value, key);
    }

    const titles = {
      symbols: "冻结股票代码",
      symbol: "股票代码",
      stock_pool_id: "原股票池 ID",
      stock_pool_revision: "原股票池 revision",
      start_date: "开始日期",
      end_date: "结束日期",
      as_of: "截至时间",
      factor: "财务因子",
      factor_direction: "排序方向",
      top_n: "持仓数量",
      rebalance: "调仓周期",
      benchmark_symbol: "基准",
      adjustment: "复权口径",
      initial_capital: "初始资金（元）",
      commission_bps: "佣金（bp）",
      slippage_bps: "滑点（bp）",
      stamp_duty_bps: "卖出印花税（bp）",
      lot_size: "买入整手（股/手）",
      source: "数据来源",
      windows: "事件窗口（交易日）",
      round_trip_cost_bps: "往返成本（bp）",
      min_events: "最少事件数",
      name: "筛选名称",
      conditions: "筛选条件",
      factors: "因子配置",
      candidate_factors: "候选排序因子",
      candidate_count: "候选股票数量",
      candidate_refresh: "候选更新频率",
      buy_rules: "买入信号",
      sell_rules: "卖出信号",
      buy_rule_mode: "买入规则组合",
      sell_rule_mode: "卖出规则组合",
      exit_on_candidate_drop: "退出候选即卖出",
      max_positions: "最大持仓数量",
      top_n_values: "持仓数量扫描",
      commission_bps_values: "佣金扫描",
      rebalance_values: "调仓周期扫描",
      quantiles: "因子分组数量",
      training_fraction: "训练集比例",
      validation_fraction: "验证集比例",
      missing_policy: "缺失值处理",
      universe_mode: "范围模式",
      universe_benchmark: "范围基准",
      classification_system: "行业分类体系",
      industry_neutralization: "行业中性化",
      max_industry_weight: "单行业持仓上限",
      require_verified_industry: "要求可信历史行业",
      walk_forward_folds: "滚动检验折数",
      max_combinations: "组合上限",
      include_industries: "包含行业",
      exclude_industries: "排除行业",
      sort_by: "排序字段",
      sort_direction: "排序方向",
    };

    function termHelp(key, label = null) {
      const item = catalog.terms?.[key];
      if (!item)
        return `<span class="term-unknown">${esc(label || key)}（暂无中文说明）</span>`;
      const visible = label === null ? item.label : label;
      return `<details class="term-help" data-term="${esc(key)}"><summary>${esc(visible)}<button type="button" aria-label="查看${esc(item.label)}解释" aria-expanded="false">?</button></summary><div class="term-card"><button class="term-close" type="button" data-term-close aria-label="关闭${esc(item.label)}解释">关闭</button><strong>${esc(item.professional)}</strong><p>${esc(item.short)}</p><p><b>口径：</b>${esc(item.calculation)}</p><p><b>例子：</b>${esc(item.example)}</p><p><b>限制：</b>${esc(item.limitations)}</p><code>${esc(item.code)}</code></div></details>`;
    }

    let termDismissBound = false;
    function wireTermHelp(docRoot = document) {
      if (
        !termDismissBound &&
        typeof document !== "undefined" &&
        typeof document.addEventListener === "function"
      ) {
        const closeTerms = (except = null, restoreFocus = false) => {
          document
            .querySelectorAll("details.term-help[open]")
            .forEach((details) => {
              if (details === except) return;
              details.open = false;
              const button = details.querySelector("button[aria-expanded]");
              button?.setAttribute("aria-expanded", "false");
              if (restoreFocus && details.contains(document.activeElement))
                button?.focus();
            });
        };
        document.addEventListener("click", (event) =>
          closeTerms(event.target.closest?.("details.term-help") || null),
        );
        document.addEventListener("keydown", (event) => {
          if (event.key === "Escape") closeTerms(null, true);
        });
        termDismissBound = true;
      }
      docRoot.querySelectorAll?.("details.term-help").forEach((details) => {
        if (details.dataset.termWired) return;
        details.dataset.termWired = "true";
        const button = details.querySelector?.("button[aria-expanded]");
        if (!button) return;
        const sync = () =>
          button.setAttribute(
            "aria-expanded",
            details.open ? "true" : "false",
          );
        details.addEventListener("toggle", sync);
        details
          .querySelector?.("[data-term-close]")
          ?.addEventListener("click", () => {
            details.open = false;
            sync();
            button.focus();
          });
        sync();
      });
    }

    return {
      esc,
      known,
      labels,
      finite,
      amount,
      stockLabel,
      percent,
      factorName,
      enumName,
      strategyName,
      display,
      titles,
      termHelp,
      wireTermHelp,
    };
  }

  root.RunCenterModules = root.RunCenterModules || {};
  root.RunCenterModules.createRunCenterFormat = createRunCenterFormat;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = { createRunCenterFormat };
  }
})(typeof globalThis !== "undefined" ? globalThis : this);
