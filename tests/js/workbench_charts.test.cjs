const test = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const vm = require("node:vm");

function element() {
  return {
    children: [], events: {}, style: {},
    setAttribute(name, value) { this[name] = value; },
    append(...items) { this.children.push(...items); },
    replaceChildren() { this.children.length = 0; },
    addEventListener(type, handler) { this.events[type] = handler; },
  };
}

function harness(withLibrary = true) {
  const series = [], chart = {
    addSeries(type, options) {
      return {setData(points) { series.push({options, points}); }};
    },
    timeScale: () => ({fitContent() {}, getVisibleLogicalRange: () => null}),
    subscribeClick(fn) { this.click = fn; },
    subscribeCrosshairMove(fn) { this.hover = fn; },
    remove() { this.removed = true; },
  };
  const window = withLibrary ? {LightweightCharts: {
    createChart: (_, options) => { chart.options = options; return chart; }, CrosshairMode: {Normal: 0}, LineSeries: {},
  }} : {};
  vm.runInNewContext(readFileSync(join(__dirname,
    "../../src/ai_quant_assistant/web/static/workbench-charts.js"), "utf8"),
    {window, document: {createElement: element}});
  return {host: element(), ui: window.WorkbenchCharts, chart, series};
}

const rows = [
  {date: "2026-11-03", portfolio_nav: 1.2, benchmark_nav: 1.1},
  {date: "2026-11-02", portfolio_nav: "1.1", benchmark_nav: null},
  {date: "2026-11-01", portfolio_nav: 1, benchmark_nav: 0},
];

test("net values retain independent gaps, zeroes, and date selection across input methods", () => {
  const {host, ui, series, chart} = harness();
  ui.drawNav(host, rows, true);
  const [, strategy, beforeGap, afterGap] = series;
  assert.equal(JSON.stringify(strategy.points.map(p => p.value)), "[1,1.1,1.2]");
  assert.equal(beforeGap.points.length, 1);
  assert.equal(beforeGap.points[0].value, 0);
  assert.equal(afterGap.points.length, 1);
  const [plot, , label, output] = host.children;
  const slider = label.children[1];
  chart.click({time: strategy.points[1].time});
  assert.equal(slider.value, "1");
  chart.hover({time: strategy.points[0].time});
  assert.match(output.textContent, /已选 2026-11-02 · 策略净值 1.1 · 基准净值 缺失/);
  plot.events.keydown({key: "ArrowRight", preventDefault() {}});
  assert.equal(slider.value, "2");
  plot.events.keydown({key: "Escape", preventDefault() {}});
  chart.hover({time: strategy.points[0].time});
  assert.match(output.textContent, /2026-11-01.*基准净值 0$/);
  ui.clear(host);
  assert.equal(chart.removed, true);
  assert.equal(host.children.length, 0);
});

test("without the renderer, the date slider still reads ambiguous and missing records", () => {
  const {host, ui} = harness(false);
  ui.drawNav(host, [...rows, {...rows[0], portfolio_nav: 2}]);
  const [plot, , label, output] = host.children;
  assert.equal(plot.hidden, true);
  assert.match(output.textContent, /多条记录有差异/);
  const slider = label.children[1];
  slider.value = "1";
  slider.events.input();
  assert.match(output.textContent, /基准净值 缺失/);
});

test("intraday comparisons align by clock and external selection does not trigger another request", () => {
  const {host, ui, chart, series} = harness();
  const selected = [];
  const ctl = ui.draw(host, [{time:"13:00", a:null, b:20}, {time:"11:30", a:10, b:null}],
    "time", [{key:"a",label:"所选日"}, {key:"b",label:"同期"}],
    {title:"成交额", intraday:true, onSelect: time => selected.push(time)});
  ctl.select("11:30");
  assert.match(host.children[2].textContent, /已选 11:30 · 所选日 10 · 同期 缺失/);
  assert.equal(selected.length, 0);
  chart.click({time:series[0].points[1].time});
  assert.deepEqual(selected, ["13:00"]);
});

test("technical subchart separates RSI from price and clears its canvas", () => {
  const {host, ui, chart, series} = harness(); host.id="technical";
  ui.drawIndicators(host,[{date:"2024-01-01",signal_close:100,rsi_14:45},{date:"2024-01-02",signal_close:110,rsi_14:55}]);
  const select=host.children[0].children[0]; select.value="rsi_14"; select.events.change();
  assert.deepEqual(JSON.parse(JSON.stringify(series.at(-1).points.map(row=>row.value))),[45,55]);
  ui.clear(host); assert.equal(chart.removed,true);
});

test("terminal shows a dated tooltip until a point is locked", () => {
  const {host, ui, series, chart} = harness();
  host.id = "zt-chart";
  ui.draw(host, rows, "date", [{key:"portfolio_nav",label:"收盘",area:true}], {title:"本地收盘"});
  const [plot, , output] = host.children;
  const [hint] = plot.children;
  const time = series[1].points[0].time;
  const point = {x:60, y:70};
  assert.equal(chart.options.timeScale.tickMarkFormatter(time, 2), "11-01");
  assert.equal(chart.options.timeScale.tickMarkFormatter(time, 1), "2026-11");
  chart.hover({time,point});
  assert.equal(hint.hidden, false);
  assert.equal(hint.textContent, "2026-11-01 · 收盘 1");
  chart.click({time});
  chart.hover({time:series[1].points[1].time,point});
  assert.equal(hint.hidden, true);
  assert.match(output.textContent, /已选 2026-11-01/);
});

test("linked charts forward zoom both ways without recursion or disposed plot updates", () => {
  function scale() {
    return {
      fitContent() {},
      getVisibleLogicalRange() { return this.range; },
      subscribeVisibleLogicalRangeChange(fn) { this.follow = fn; },
      setVisibleLogicalRange(range) { this.range = range; this.follow(range); },
    };
  }
  const left = scale(), right = scale();
  const {host, ui, chart} = harness();
  chart.timeScale = () => left;
  const control = ui.drawNav(host, rows);
  const [plot] = host.children;
  plot.isConnected = true;
  control.syncWith({timeScale:right});
  left.setVisibleLogicalRange({from:0, to:2});
  assert.equal(right.range, left.range);
  right.setVisibleLogicalRange({from:1, to:2});
  assert.equal(right.range, left.range);
  plot.isConnected = false;
  left.setVisibleLogicalRange({from:0, to:2});
  assert.equal(right.range.from, 1);
});

test("market heat Escape returns both readout and score breakdown to latest snapshot", () => {
  const {host, ui, series, chart} = harness();
  const selected = [];
  ui.draw(host, rows, "date", [{key:"portfolio_nav",label:"热度"}], {
    title:"热度", onSelect:day=>selected.push(day), resetOnEscape:true
  });
  const [plot, , output] = host.children;
  chart.click({time:series[1].points[0].time});
  plot.events.keydown({key:"Escape",preventDefault() {}});
  assert.deepEqual(selected, ["2026-11-01","2026-11-03"]);
  assert.match(output.textContent,/2026-11-03/);
});
