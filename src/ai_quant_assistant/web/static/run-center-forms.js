/* Form field renderers, daily-signal rule editors, templates, and validation helpers. */
(function (root) {
  function createRunCenterForms({ catalog, fmt }) {
    const { esc, known, factorName, enumName, titles, termHelp } = fmt;

    function ruleText(rule = {}) {
      const op =
        {
          above: "高于",
          below: "低于",
          cross_above: "从下方向上穿越",
          cross_below: "从上方向下穿越",
        }[rule.operator] ||
        rule.operator ||
        "未选择";
      if (rule.kind === "rsi_threshold")
        return `RSI(${rule.window ?? "N"})${op}${rule.threshold ?? "阈值"}（0～100）`;
      if (rule.kind === "atr_threshold")
        return `ATR(${rule.window ?? "N"})${op}${rule.threshold ?? "阈值"}（信号价格单位）`;
      if (rule.kind === "macd_cross")
        return `MACD(12,26,9) DIF${op} DEA；固定周期，至少35个交易日预热`;
      if (rule.kind === "bollinger")
        return `收盘价${op}${rule.operator === "above" ? "上" : "下"}轨；SMA(${rule.window ?? "N"}) ± 2倍标准差`;
      if (rule.kind === "close_vs_ma")
        return `收盘价${op} MA${rule.window ?? "N"}（持续状态）`;
      if (rule.kind === "ma_compare")
        return `MA${rule.short_window ?? "短"}${op} MA${rule.long_window ?? "长"}（持续状态）`;
      if (rule.kind === "ma_cross")
        return `MA${rule.short_window ?? "短"}${op} MA${rule.long_window ?? "长"}（变化事件）`;
      if (rule.kind === "return_threshold") {
        const threshold = Number.isFinite(rule.threshold)
          ? `${(rule.threshold * 100).toFixed(2)}%（原值 ${rule.threshold}）`
          : "未填写阈值";
        return `${rule.window ?? "N"} 日涨跌幅${op}${threshold}`;
      }
      return `${rule.kind || "未知规则"}（暂无中文说明）`;
    }

    function factorRow(item = { code: "roe", weight: 1, direction: "desc" }) {
      const options = { ...catalog.factors };
      if (!options[item.code]) options[item.code] = "暂无中文名称";
      return `<div class="factor-editor-row"><label>因子<select data-factor-code>${Object.keys(
        options,
      )
        .map(
          (k) =>
            `<option value="${esc(k)}" ${k === item.code ? "selected" : ""}>${esc(factorName(k))}</option>`,
        )
        .join(
          "",
        )}</select></label><label>相对权重<input data-factor-weight type="number" min="0.001" max="1000" step="any" value="${esc(item.weight)}"></label><label>方向<select data-factor-direction>${["desc", "asc"].map((k) => `<option value="${k}" ${k === item.direction ? "selected" : ""}>${esc(enumName(k))}</option>`).join("")}</select></label><button data-factor-remove type="button">移除</button></div>`;
    }

    function candidateFactorRow(
      item = { code: "roe", weight: 1, direction: "desc" },
    ) {
      return `<div class="factor-editor-row candidate-factor-row"><label>因子代码<input data-candidate-code list="candidate-factor-codes" value="${esc(item.code)}"><small>${esc(factorName(item.code))}；可用财务代码、return_N 或 ma_deviation_N</small></label><label>相对权重 ${termHelp("factor_weight", "")}<input data-candidate-weight type="number" min="0.001" max="1000" step="any" value="${esc(item.weight)}"><small>用于合成候选得分，不代表持仓资金比例</small></label><label>方向<select data-candidate-direction>${["desc", "asc"].map((k) => `<option value="${k}" ${k === item.direction ? "selected" : ""}>${esc(enumName(k))}</option>`).join("")}</select></label><button data-candidate-remove type="button">移除</button></div>`;
    }

    function signalRuleRow(
      item = {
        kind: "ma_cross",
        operator: "cross_above",
        window: null,
        short_window: 5,
        long_window: 20,
        threshold: null,
      },
      side = "buy",
    ) {
      const kinds = {
        close_vs_ma: "收盘价与均线",
        ma_compare: "双均线状态",
        ma_cross: "双均线交叉",
        return_threshold: "区间涨跌幅阈值",
        rsi_threshold: "RSI 阈值（0～100）",
        atr_threshold: "ATR 阈值（价格单位）",
        macd_cross: "MACD 交叉（12/26/9）",
        bollinger: "布林带突破（2倍标准差）",
      };
      const operators = {
        above: "高于",
        below: "低于",
        cross_above: "上穿",
        cross_below: "下穿",
      };
      return `<div class="signal-rule-row" data-rule-side="${side}"><label>规则类型<select data-rule-kind>${Object.entries(kinds).map(([k, v]) => `<option value="${k}" ${k === item.kind ? "selected" : ""}>${v}（${k}）</option>`).join("")}</select></label><label>比较方向<select data-rule-operator>${Object.entries(operators).map(([k, v]) => `<option value="${k}" ${k === item.operator ? "selected" : ""}>${v}（${k}）</option>`).join("")}</select></label><label>周期 N（交易日）<input data-rule-window type="number" min="1" max="250" value="${esc(item.window ?? "")}"></label><label>短周期（交易日）<input data-rule-short type="number" min="2" max="250" value="${esc(item.short_window ?? "")}"></label><label>长周期（交易日）<input data-rule-long type="number" min="2" max="250" value="${esc(item.long_window ?? "")}"></label><label>阈值（涨跌幅用小数；RSI 用0～100；ATR 用价格单位）<input data-rule-threshold type="number" step="any" value="${esc(item.threshold ?? "")}"></label><p class="rule-explanation">${esc(ruleText(item))}</p><button data-rule-remove type="button">移除</button></div>`;
    }

    const dailyTemplates = {
      rsi: {
        buy_rules: [
          { kind: "rsi_threshold", operator: "below", window: 14, threshold: 30 },
        ],
        sell_rules: [
          { kind: "rsi_threshold", operator: "above", window: 14, threshold: 70 },
        ],
        buy_rule_mode: "all",
        sell_rule_mode: "any",
      },
      macd: {
        buy_rules: [{ kind: "macd_cross", operator: "cross_above" }],
        sell_rules: [{ kind: "macd_cross", operator: "cross_below" }],
        buy_rule_mode: "all",
        sell_rule_mode: "any",
      },
      ma_cross: {
        buy_rules: [
          {
            kind: "ma_cross",
            operator: "cross_above",
            window: null,
            short_window: 5,
            long_window: 20,
            threshold: null,
          },
        ],
        sell_rules: [
          {
            kind: "ma_cross",
            operator: "cross_below",
            window: null,
            short_window: 5,
            long_window: 20,
            threshold: null,
          },
        ],
        buy_rule_mode: "all",
        sell_rule_mode: "any",
      },
      trend_state: {
        buy_rules: [
          {
            kind: "close_vs_ma",
            operator: "above",
            window: 20,
            short_window: null,
            long_window: null,
            threshold: null,
          },
        ],
        sell_rules: [
          {
            kind: "close_vs_ma",
            operator: "below",
            window: 20,
            short_window: null,
            long_window: null,
            threshold: null,
          },
        ],
        buy_rule_mode: "all",
        sell_rule_mode: "any",
      },
      momentum_confirm: {
        buy_rules: [
          {
            kind: "return_threshold",
            operator: "above",
            window: 20,
            short_window: null,
            long_window: null,
            threshold: 0.05,
          },
          {
            kind: "close_vs_ma",
            operator: "above",
            window: 20,
            short_window: null,
            long_window: null,
            threshold: null,
          },
        ],
        sell_rules: [
          {
            kind: "return_threshold",
            operator: "below",
            window: 20,
            short_window: null,
            long_window: null,
            threshold: -0.03,
          },
          {
            kind: "close_vs_ma",
            operator: "below",
            window: 20,
            short_window: null,
            long_window: null,
            threshold: null,
          },
        ],
        buy_rule_mode: "all",
        sell_rule_mode: "any",
      },
    };

    function dailySignalIssues(params, scopeSize) {
      const issues = [];
      const add = (code, message, target, fieldName = null, fix = null) =>
        issues.push({ code, message, target, field: fieldName, fix });
      if (
        (!Array.isArray(params.candidate_factors) ||
          !params.candidate_factors.length) &&
        scopeSize !== 1
      )
        add(
          "empty_candidate_factors",
          "只有冻结范围恰好一只股票时，才可以不设置候选因子。多股范围请增加候选排序因子；调整后重新检查本地数据。",
          "center-daily-candidates",
        );
      if (!params.buy_rules?.length)
        add(
          "empty_buy_rules",
          "买入规则为空。空规则不会被解释为始终满足，请至少添加一条买入规则；修改后需要重新检查数据。",
          "center-daily-buy",
        );
      if (!params.sell_rules?.length)
        add(
          "empty_sell_rules",
          "卖出规则为空。现有引擎要求至少一条卖出规则；修改后需要重新检查数据。",
          "center-daily-sell",
        );
      for (const [side, rules] of [
        ["买入", params.buy_rules || []],
        ["卖出", params.sell_rules || []],
      ])
        rules.forEach((rule, index) => {
          if (
            ["ma_compare", "ma_cross"].includes(rule.kind) &&
            !(
              rule.short_window >= 2 &&
              rule.short_window < rule.long_window &&
              rule.long_window <= 250
            )
          )
            add(
              "invalid_ma_windows",
              `${side}规则 ${index + 1}：MA 短周期当前为 ${known(rule.short_window)}，长周期为 ${known(rule.long_window)}。短周期必须小于长周期，且均在 2～250 之间，例如 MA5 与 MA20；修改后需要重新检查数据。`,
              side === "买入" ? "center-daily-buy" : "center-daily-sell",
            );
          const low = rule.kind === "return_threshold" ? 1 : 2;
          if (
            [
              "close_vs_ma",
              "return_threshold",
              "rsi_threshold",
              "atr_threshold",
              "bollinger",
            ].includes(rule.kind) &&
            !(rule.window >= low && rule.window <= 250)
          )
            add(
              "invalid_rule_window",
              `${side}规则 ${index + 1}：周期当前为 ${known(rule.window)}，合法范围为 ${low}～250 个交易日；修改后需要重新检查数据。`,
              side === "买入" ? "center-daily-buy" : "center-daily-sell",
            );
          if (
            ["rsi_threshold", "atr_threshold"].includes(rule.kind) &&
            (!Number.isFinite(rule.threshold) ||
              rule.threshold < 0 ||
              (rule.kind === "rsi_threshold" && rule.threshold > 100))
          )
            add(
              "invalid_indicator_threshold",
              `${side}规则 ${index + 1}：RSI 阈值需在0～100之间，ATR阈值需为非负价格数值。`,
              side === "买入" ? "center-daily-buy" : "center-daily-sell",
            );
          if (
            rule.kind === "return_threshold" &&
            !Number.isFinite(rule.threshold)
          )
            add(
              "missing_return_threshold",
              `${side}规则 ${index + 1}：涨跌幅阈值未填写，例如 0.05 表示 5%；修改后需要重新检查数据。`,
              side === "买入" ? "center-daily-buy" : "center-daily-sell",
            );
        });
      if (Number.isFinite(scopeSize) && params.candidate_count > scopeSize)
        add(
          "candidate_exceeds_scope",
          `候选数量当前为 ${params.candidate_count}，冻结股票范围只有 ${scopeSize} 只。请减少候选数量或扩大范围；修改后需要重新检查数据。`,
          "center-daily-candidates",
          "candidate_count",
          scopeSize > 0
            ? {
                field: "candidate_count",
                value: scopeSize,
                label: `改为 ${scopeSize} 只`,
              }
            : null,
        );
      if (params.max_positions > params.candidate_count)
        add(
          "positions_exceed_candidates",
          `最大持仓数量当前为 ${params.max_positions}，候选数量为 ${params.candidate_count}。最大持仓数量不能大于候选数量；修改后需要重新检查数据。`,
          "center-execution-details",
          "max_positions",
          {
            field: "max_positions",
            value: params.candidate_count,
            label: `改为 ${params.candidate_count}`,
          },
        );
      if (params.start_date && params.end_date && params.start_date >= params.end_date)
        add(
          "invalid_date_range",
          `开始日期 ${params.start_date} 不早于结束日期 ${params.end_date}。请调整区间；修改后需要重新检查数据。`,
          "center-scope-section",
          "start_date",
        );
      return issues;
    }

    function validateDailySignal(params, scopeSize) {
      return dailySignalIssues(params, scopeSize).map((item) => item.message);
    }

    function dailySignalSummary(params = {}, scopeSize = params.symbols?.length) {
      const refresh =
        catalog.enums[params.candidate_refresh] ||
        params.candidate_refresh ||
        "未知频率";
      const factors = (params.candidate_factors || [])
        .map(
          (item) =>
            `${factorName(item.code)}${item.direction === "desc" ? "从高到低" : "从低到高"}（相对权重 ${known(item.weight)}）`,
        )
        .join("、");
      const rules = (side) =>
        (params[side + "_rules"] || []).map(ruleText).join("；") || "未配置";
      const selection = factors
        ? `${refresh}更新候选股票，根据${factors}合成得分，选择前 ${known(params.candidate_count)} 只。候选名单更新与每日信号检查是两个过程。`
        : scopeSize === 1
          ? "单只冻结股票直接参与每日信号检查，不使用候选因子排序；候选得分和排名不适用。"
          : "尚未配置候选因子；仅单只冻结股票可以跳过排序，多股范围须先添加候选因子。";
      return `${selection}每天收盘后检查候选股票；买入规则${enumName(params.buy_rule_mode)}：${rules("buy")}。满足时生成买入指令，最早在下一交易日开盘按滑点、费用、整手和资金约束尝试成交。卖出规则${enumName(params.sell_rule_mode)}：${rules("sell")}；${params.exit_on_candidate_drop ? "退出候选名单时也生成卖出指令" : "退出候选名单后继续持有，直到出现卖出信号"}。卖出受限时保留退出意图并继续尝试，回测结束不会隐含强制平仓。`;
    }

    function field(key, value, schema) {
      const alternatives = schema.anyOf || [schema];
      const s = alternatives.find((x) => x.type !== "null") || schema;
      const type = s.type || "string";
      const id = "copy-" + key;
      let input;
      if (key === "factors")
        return `<div class="factor-editor" data-factor-editor><p>因子组合：相对权重为合成得分输入，不代表资金百分比。</p><div id="center-factor-rows">${value.map(factorRow).join("")}</div><button id="center-factor-add" type="button">增加因子</button></div>`;
      if (key === "candidate_factors")
        return `<div class="factor-editor" data-candidate-editor><p>冻结范围只有一只股票时，可删除所有候选因子，该股票直接参与每日买卖信号检查。多只股票仍须至少一个候选因子来排序；MA 买卖信号决定何时交易。return_N 为 N 日涨跌幅；ma_deviation_N 为收盘价相对 MA(N) 偏离率。权重不是资金比例。</p><datalist id="candidate-factor-codes">${Object.keys(catalog.factors).map((k) => `<option value="${esc(k)}">`).join("")}<option value="return_20"><option value="ma_deviation_20"></datalist><div id="center-candidate-factor-rows">${value.map(candidateFactorRow).join("")}</div><button id="center-candidate-factor-add" type="button">增加候选因子</button></div>`;
      if (["buy_rules", "sell_rules"].includes(key)) {
        const side = key === "buy_rules" ? "buy" : "sell";
        return `<div class="signal-rule-editor" data-signal-editor="${side}"><p>${side === "buy" ? "买入" : "卖出"}规则使用当日收盘后已完成的数据。</p><div id="center-${side}-rule-rows">${value.map((x) => signalRuleRow(x, side)).join("")}</div><button data-rule-add="${side}" type="button">增加${side === "buy" ? "买入" : "卖出"}规则</button></div>`;
      }
      if (key === "symbols")
        return `<label for="${id}">冻结股票代码（空格或换行分隔）<textarea id="${id}" data-param="symbols" data-type="symbols" aria-describedby="error-${id}">${esc(value.join("\n"))}</textarea><small id="error-${id}" class="field-error" aria-live="assertive"></small></label>`;
      if (key === "factor")
        input = `<select id="${id}" data-param="${key}" data-type="string">${Object.keys(
          {
            ...catalog.factors,
            [value]: catalog.factors[value] || "暂无中文名称",
          },
        )
          .map(
            (k) =>
              `<option value="${esc(k)}" ${k === value ? "selected" : ""}>${esc(factorName(k))}</option>`,
          )
          .join("")}</select>`;
      else if (
        ["top_n_values", "commission_bps_values", "rebalance_values"].includes(
          key,
        )
      )
        input = `<input id="${id}" data-param="${key}" data-type="${key === "rebalance_values" ? "words" : "numbers"}" value="${esc(value.join(" "))}"><small>${key === "rebalance_values" ? "monthly：按月；quarterly：按季度；空格分隔" : "数字以空格分隔；沿用原组合数量限制"}</small>`;
      else if (type === "boolean")
        input = `<select id="${id}" data-param="${key}" data-type="boolean"><option value="true" ${value === true ? "selected" : ""}>是</option><option value="false" ${value === false ? "selected" : ""}>否</option></select>`;
      else if (s.enum)
        input = `<select id="${id}" data-param="${key}" data-type="${type}">${s.enum.map((v) => `<option value="${esc(v)}" ${v === value ? "selected" : ""}>${esc(enumName(v, key))}</option>`).join("")}</select>`;
      else if (type === "array" || type === "object")
        input = `<textarea id="${id}" data-param="${key}" data-type="json" spellcheck="false">${esc(JSON.stringify(value, null, 2))}</textarea>`;
      else
        input = `<input id="${id}" data-param="${key}" data-type="${type}" type="${["number", "integer"].includes(type) ? "number" : s.format === "date" ? "date" : "text"}" ${["number", "integer"].includes(type) ? 'step="any"' : ""} value="${esc(value ?? "")}">`;
      const helpKey = {
        slippage_bps: "slippage",
        commission_bps: "bp",
        stamp_duty_bps: "bp",
        adjustment: value === "qfq" ? "qfq" : null,
      }[key];
      return `<label for="${id}">${esc(titles[key] || key)}${helpKey ? termHelp(helpKey, "") : ""}${input}<small id="error-${id}" class="field-error" aria-live="assertive"></small></label>`;
    }

    function readParams(form, original) {
      const params = structuredClone(original);
      for (const input of form.querySelectorAll("[data-param]")) {
        const k = input.dataset.param,
          t = input.dataset.type,
          v = input.value;
        params[k] = ["symbols", "words", "numbers"].includes(t)
          ? v
              .trim()
              .split(/[\s,，]+/)
              .filter(Boolean)
              .map((x) => (t === "numbers" ? Number(x) : x))
          : t === "json"
            ? JSON.parse(v)
            : t === "boolean"
              ? v === "true"
              : ["number", "integer"].includes(t)
                ? v === ""
                  ? null
                  : Number(v)
                : v;
      }
      if (form.querySelector?.("[data-factor-editor]"))
        params.factors = [...form.querySelectorAll(".factor-editor-row")].map(
          (r) => ({
            code: r.querySelector("[data-factor-code]").value,
            weight: Number(r.querySelector("[data-factor-weight]").value),
            direction: r.querySelector("[data-factor-direction]").value,
          }),
        );
      if (form.querySelector?.("[data-candidate-editor]"))
        params.candidate_factors = [
          ...form.querySelectorAll(".candidate-factor-row"),
        ].map((r) => ({
          code: r.querySelector("[data-candidate-code]").value.trim(),
          weight: Number(r.querySelector("[data-candidate-weight]").value),
          direction: r.querySelector("[data-candidate-direction]").value,
        }));
      for (const side of ["buy", "sell"])
        if (form.querySelector?.(`[data-signal-editor="${side}"]`))
          params[side + "_rules"] = [
            ...form.querySelectorAll(`[data-rule-side="${side}"]`),
          ].map((r) => {
            const number = (key) => {
              const value = r.querySelector(key).value;
              return value === "" ? null : Number(value);
            };
            return {
              kind: r.querySelector("[data-rule-kind]").value,
              operator: r.querySelector("[data-rule-operator]").value,
              window: number("[data-rule-window]"),
              short_window: number("[data-rule-short]"),
              long_window: number("[data-rule-long]"),
              threshold: number("[data-rule-threshold]"),
            };
          });
      return params;
    }

    function restoreDataPlanConfiguration(configuration, plan, expectedKind) {
      const input = plan?.input;
      if (input?.research_type !== expectedKind)
        throw Error(
          `计划类型 ${known(input?.research_type)} 与当前页面 ${expectedKind} 不一致`,
        );
      if (
        !input.parameters ||
        typeof input.parameters !== "object" ||
        Array.isArray(input.parameters)
      )
        throw Error("补齐计划没有保存可恢复的策略参数");
      if (
        !Array.isArray(input.resolved_symbols) ||
        !input.resolved_symbols.length
      )
        throw Error("补齐计划没有保存冻结股票范围，不能使用当前默认股票池替代");
      const params = structuredClone(input.parameters);
      // Keep an editable explicit-symbol field available without changing the
      // frozen pool identity. currentParams removes it while a pool is selected.
      if (params.stock_pool_id && params.symbols == null) params.symbols = [];
      return {
        ...configuration,
        params,
        scope: [...input.resolved_symbols],
        source_run_id: null,
        warnings: [
          ...(configuration.warnings || []),
          `已从补齐计划 ${plan.plan_id} 恢复冻结参数和 ${input.resolved_symbols.length} 只股票；尚未运行策略。`,
        ],
      };
    }

    function normalizedParameterIdentity(value) {
      const normalized = structuredClone(value || {});
      if (normalized.stock_pool_id) delete normalized.symbols;
      return normalized;
    }

    return {
      ruleText,
      factorRow,
      candidateFactorRow,
      signalRuleRow,
      dailyTemplates,
      dailySignalIssues,
      validateDailySignal,
      dailySignalSummary,
      field,
      readParams,
      restoreDataPlanConfiguration,
      normalizedParameterIdentity,
    };
  }

  root.RunCenterModules = root.RunCenterModules || {};
  root.RunCenterModules.createRunCenterForms = createRunCenterForms;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = { createRunCenterForms };
  }
})(typeof globalThis !== "undefined" ? globalThis : this);
