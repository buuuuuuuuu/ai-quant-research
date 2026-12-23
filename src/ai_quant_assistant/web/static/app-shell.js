/* Shared navigation. Only explicit search queries read local securities. */
(() => {
  const routes = {
    "data-explorer": "/data",
    "managed-stock-panel": "/data",
    "stock-pools": "/data/pools",
    universe: "/data/pools",
    operations: "/system",
    copilot: "/research/copilot",
    backtest: "/backtests/new",
    results: "/backtests/new",
    "factor-lab": "/backtests/factors",
    screener: "/backtests/screen",
    "research-data-panel": "/data",
  };
  const resolve = (hash, search = "") => {
    const anchor = hash.replace(/^#/, "");
    return routes[anchor] ? `${routes[anchor]}${search}#${anchor}` : null;
  };
  if (typeof module !== "undefined") module.exports = { resolve };
  if (typeof document === "undefined") return;
  const sidebar = document.getElementById("app-navigation"),
    toggle = document.getElementById("nav-toggle"),
    backdrop = document.getElementById("nav-backdrop");
  if (!sidebar) return;
  const root = document.documentElement;
  const pref = (key, value) => {
    try {
      if (value == null) return localStorage.getItem("zt." + key);
      localStorage.setItem("zt." + key, value);
    } catch { /* Storage may be disabled. */ }
  };
  const theme = document.getElementById("zt-theme");
  const charts = new WeakMap();
  function paintChart(chart) {
    const css = getComputedStyle(root);
    const grid = {color:css.getPropertyValue("--line-soft").trim()};
    chart.applyOptions({
      layout: {background:{type:"solid",color:css.getPropertyValue("--paper").trim()},
               textColor:css.getPropertyValue("--muted").trim()},
      grid:{vertLines:grid, horzLines:grid},
      rightPriceScale:{borderColor:grid.color}, timeScale:{borderColor:grid.color}
    });
  }
  window.ztThemeChart = (plot, chart) => {
    plot.dataset.ztChart = "";
    charts.set(plot, chart);
    paintChart(chart);
  };
  function applyTheme(dark) {
    root.dataset.theme = dark ? "dark" : "light";
    theme.title = dark ? "切换浅色主题" : "切换深色主题";
    theme.setAttribute("aria-label", theme.title);
    document.querySelectorAll("[data-zt-chart]").forEach(el => paintChart(charts.get(el)));
  }
  applyTheme(pref("theme") === "dark");
  theme.onclick = () => {
    applyTheme(root.dataset.theme !== "dark");
    pref("theme",root.dataset.theme);
  };
  const dialog = document.getElementById("zt-command");
  const input = dialog.querySelector("input");
  const results = document.getElementById("zt-matches");
  const destinations = [...sidebar.querySelectorAll("a"), document.querySelector(".app-topbar-shortcut")]
    .map(link => [link.textContent.trim(), link.href])
    .concat([["回测历史","/backtests/history"], ["日线信号策略","/backtests/daily-signals"],
             ["财务因子回测","/backtests/new"], ["条件选股","/backtests/screen"], ["股票池管理","/data/pools"]]);
  let timer, generation = 0;
  function search() {
    const query = input.value.trim();
    const own = ++generation;
    clearTimeout(timer);
    results.replaceChildren();
    function add(name, href) {
      const link = document.createElement("a");
      link.href = href;
      link.textContent = name;
      results.append(link);
    }
    for (const [name, href] of destinations)
      if (name.toLowerCase().includes(query.toLowerCase())) add(name, href);
    if (!query) return;
    timer = setTimeout(async () => {
      try {
        const response = await fetch("/api/v1/stock-pools/securities/search?limit=8&query=" + encodeURIComponent(query));
        if (!response.ok) throw Error();
        const rows = await response.json();
        if (generation !== own) return;
        for (const row of rows)
          add(row.name + "　" + row.symbol, "/stocks/" + encodeURIComponent(row.symbol));
        if (!results.childElementCount) results.textContent = "未找到相关股票或功能";
      } catch {
        if (generation === own) results.append("本地股票搜索暂不可用");
      }
    }, 240);
  }
  function showSearch() {
    if (dialog.open) return;
    input.value = "";
    search();
    dialog.showModal();
    input.focus();
  }
  document.getElementById("zt-search").onclick = showSearch;
  dialog.onkeydown = e => {
    if (e.key === "Escape" && !e.isComposing) {
      // A search input otherwise consumes Escape to clear the text first.
      e.preventDefault();
      e.stopPropagation();
      dialog.close();
    }
  };
  dialog.onclose = () => { generation++; clearTimeout(timer); };
  dialog.onclick = e => { if (e.target.closest("a")) dialog.close(); };
  input.oninput = search;
  input.onkeydown = e => {
    if (e.key === "Enter" && !e.isComposing) {
      e.preventDefault();
      results.querySelector("a")?.click();
    }
    if (e.key === "ArrowDown") results.querySelector("a")?.focus();
  };
  document.addEventListener("keydown", e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      showSearch();
    }
  });
  const mobile = window.matchMedia("(max-width:1100px)");
  let preferCompact = pref("compact") === "yes";
  const setOpen = (open, focus = false) => {
    const compact = !mobile.matches && preferCompact;
    root.classList.toggle("zt-compact", compact);
    sidebar.classList.toggle("is-open", open);
    toggle.setAttribute("aria-expanded", String(mobile.matches ? open : !compact));
    toggle.setAttribute("aria-label", (mobile.matches ? open : !compact) ? "收起导航" : "打开导航");
    backdrop.hidden = !open;
    sidebar.inert = mobile.matches && !open;
    if (focus) (open ? sidebar.querySelector("a") : toggle).focus();
  };
  toggle.addEventListener("click", () => {
    if (mobile.matches) setOpen(!sidebar.classList.contains("is-open"), true);
    else {
      preferCompact = !preferCompact;
      pref("compact",preferCompact ? "yes" : "no");
      setOpen(false);
    }
  });
  sidebar.addEventListener("click", e => {
    if (mobile.matches && e.target.closest("a")) setOpen(false);
  });
  sidebar.querySelectorAll("a").forEach(link => {
    link.title = link.textContent.trim();
    link.setAttribute("aria-label",link.title);
  });
  backdrop.addEventListener("click", () => setOpen(false, true));
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && mobile.matches && toggle.getAttribute("aria-expanded") === "true")
      setOpen(false, true);
    if (
      e.key === "Tab" &&
      mobile.matches &&
      toggle.getAttribute("aria-expanded") === "true"
    ) {
      const links = [toggle, ...sidebar.querySelectorAll("a,button")];
      const first = links[0],
        last = links.at(-1);
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    }
  });
  mobile.addEventListener("change", () => setOpen(false));
  setOpen(false);
  const path = location.pathname;
  function highlight() {
    const group = path === "/" && location.hash === "#watch" ? "watch"
      : path === "/backtests/factors" ? "lab"
      : ["/market/heat", "/market/heat/sources", "/market/heat/behavior"].includes(path) ? "heat"
      : path.startsWith("/market/") ? (path === "/market/national-team" ? "national-team" : path === "/market/gold" ? "gold" : "market")
      : path.startsWith("/backtests") ? "backtests"
      : path.startsWith("/data") ? "data"
      : path === "/system" ? "system"
      : path.startsWith("/research") || path.startsWith("/stocks/") ? "research" : "overview";
    sidebar.querySelector("[aria-current]")?.removeAttribute("aria-current");
    const link = sidebar.querySelector(`[data-nav="${group}"]`);
    link.setAttribute("aria-current", "page");
    document.getElementById("zt-section").textContent = link.title;
  }
  highlight();
  window.addEventListener("hashchange",highlight);
  const main = document.querySelector("main");
  if (main) main.id = "page-content";
  function legacy() {
    const query = new URLSearchParams(location.search);
    let target = resolve(location.hash, location.search);
    if (path === "/" && !target && query.has("stock"))
      target = `${query.has("event") ? "/data" : "/backtests/new"}${location.search}${location.hash}`;
    if (
      target &&
      new URL(target, location.origin).pathname !== location.pathname
    )
      location.replace(target);
  }
  legacy();
  window.addEventListener("hashchange", legacy);
  document.addEventListener("click", (e) => {
    const link = e.target.closest("a[href^='#']");
    if (!link) return;
    const target = resolve(link.getAttribute("href"), location.search);
    if (
      target &&
      new URL(target, location.origin).pathname !== location.pathname
    ) {
      e.preventDefault();
      location.assign(target);
    }
  });
})();
