(() => {
  const $ = id => document.getElementById("heat-" + id);
  const demo = document.querySelector("main.heat").dataset.demo === "1";
  const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
  const fmt = n => Number.isFinite(n) ? n.toFixed(2) : "—";
  const pct = n => Number.isFinite(n) ? (n > 0 ? "+" : "") + fmt(n) + "%" : "—";
  const signed = n => Number.isFinite(n) ? (n > 0 ? "+" : "") + fmt(n) : "—";
  const tone = n => n > 0 ? "up" : n < 0 ? "down" : "";
  const count = n => n == null ? "—" : n.toLocaleString("zh-CN");
  const money = n => !Number.isFinite(n) ? "—" : n >= 1e12 ? fmt(n / 1e12) + " 万亿" : fmt(n / 1e8) + " 亿";
  const empty = msg => '<p class="heat-note">' + esc(msg) + '</p>';
  const pressed = (el, active) => el.setAttribute("aria-pressed", String(active));
  const tabs = (id, key, value) => {
    for (const b of $(id).children) pressed(b, b.dataset[key] === String(value));
  };
  const QLABEL = {leading:"领涨热点", distribution:"抛压热点", resilient:"冷门抗跌", weak:"冷门弱势"};
  const QCOLOR = {leading:"#dc394a", distribution:"#d97706", resilient:"#377aff", weak:"#07805f"};

  function options(el, dates) {
    el.replaceChildren(...dates.slice().reverse().map(d => new Option(d,d)));
  }
  async function apiFetch(url, params={}, init={}) {
    const query = new URLSearchParams(params);
    if (demo) query.set("demo","true");
    const response = await fetch(url + "?" + query, {cache:"no-store",...init});
    if (response.status === 401) throw Error("登录已过期，请重新登录。");
    if (!response.headers.get("content-type")?.includes("json")) throw Error("无法读取快照，请稍后重试。");
    const json = await response.json();
    if (!response.ok) throw Error(json.detail || "读取失败");
    return json;
  }
  const request = (path, params={}, init={}) => apiFetch("/api/v1/market-heat" + path, params, init);

  let data, series, chart, current, mode="concept", list="boards", range=30, expanded=false;
  let selected="market", revision=0, detailRevision=0, memberRevision=0;
  let view="overview", bkind="concept", bsort="hot", bstat=false, bExpanded=false, qFilter="";
  let boardsData=null, boardsSelected="", boardsMembers=[], boardsRevision=0, sideMemberRevision=0;
  let sentData=null, sentHistory=null, sentRange=30, sentChart=null, sentRevision=0;
  const opened=new Set();
  const sentOpened=new Set();
  let activeRoleWhy="";

  const boards = () => data.boards.filter(r => r.kind===mode);

  function setView(next) {
    view = next;
    for (const b of $("view-tabs").children) pressed(b, b.dataset.view === next);
    $("panel-overview").hidden = next !== "overview";
    $("panel-boards").hidden = next !== "boards";
    $("panel-sentiment").hidden = next !== "sentiment";
    if (!data) return;
    if (next === "overview") { map(); if (series) chart?.resize?.(); }
    if (next === "boards") {
      if (boardsData && boardsData.date === data.meta.date && boardsData.kind === bkind && boardsData.sort === bsort && boardsData.stat === bstat) {
        renderBoardsTable();
        renderQuadrant(boardsData);
        renderSideMembers();
      } else {
        loadBoards();
      }
    }
    if (next === "sentiment") {
      if (sentData && sentData.date === data.meta.date && sentHistory) {
        renderSentimentTab();
        drawSentChart();
      } else {
        loadSentiment();
      }
    }
  }

  function summary() {
    const m=data.market;
    $("strip").innerHTML = '<button data-key="market" aria-label="查看市场情绪评分"><i class="heat-meter" style="--percent:'+
      (m.score ?? 0)+'%"></i><span>市场热度<strong>'+fmt(m.score)+'</strong></span></button>' +
      [["上涨家数",count(m.adv),"up"],["下跌家数",count(m.dec),"down"],["涨停池",count(m.up),"up"],
       ["跌停池",count(m.down),"down"],["成交额",money(m.amount),""]]
      .map(([label,val,cls])=>`<div><span>${label}</span><strong class="${cls}">${val}</strong></div>`).join("");
    const meta=data.meta;
    $("source").textContent=[meta.source,meta.date,"有效样本 "+count(m.count)+" / "+count(meta.count)+" 家",
      "沪深300 "+pct(meta.benchmark),meta.observed && "采集于 "+meta.observed.slice(11,19)+"（北京时间）",
      ...meta.warnings].filter(Boolean).join("　·　");
  }

  function map() {
    if (!data || !$("map").clientWidth || view !== "overview") return;
    const items=boards().slice().sort((a,b)=>b.amount-a.amount).slice(0,16);
    const host=$("map");
    host.replaceChildren();
    tabs("mode","mode",mode);
    function split(rows,x,y,w,h) {
      if (rows.length===1) {
        const r=rows[0], b=document.createElement("button");
        const positive=r.change>=0, level=Math.min(1,Math.abs(r.change)/3);
        b.dataset.key=r.key;
        b.title=r.name+"　"+pct(r.change)+"　成交 "+money(r.amount)+"　热度 "+fmt(r.score);
        b.setAttribute("aria-label",b.title);
        pressed(b,r.key===selected);
        const size=Math.min(22,Math.max(12,Math.min(h/3.4,(w-9)/Math.max(4,r.name.length))));
        const hue=positive?355:160;
        const sat=20+level*53;
        const lum=positive?50-level*6:40-level*10;
        Object.assign(b.style,{left:x+"px",top:y+"px",width:Math.max(w-2,0)+"px",height:Math.max(h-2,0)+"px",
          fontSize:size+"px",background:`hsl(${hue} ${sat}% ${lum}%)`});
        b.innerHTML="<b>"+esc(r.name)+"</b>"+(h>39&&w>50?"<span>"+pct(r.change)+"</span>":"");
        host.append(b);
        return;
      }
      const total=rows.reduce((a,r)=>a+r.amount,0);
      let k=1,sum=rows[0].amount;
      while (k<rows.length-1 && sum+rows[k].amount/2<total/2) sum+=rows[k++].amount;
      const ratio=sum/total;
      const dx=w>=h?w*ratio:0,dy=w<h?h*ratio:0;
      split(rows.slice(0,k),x,y,dx||w,dy||h);
      split(rows.slice(k),x+dx,y+dy,w-dx,h-dy);
    }
    if (items.length) split(items,0,0,host.clientWidth,host.clientHeight);
    else host.innerHTML=empty("本日未取得该分类，试试切换板块类型。");
  }
  if (typeof ResizeObserver === "function") new ResizeObserver(map).observe($("map"));

  function spark(values) {
    const path=values.map((n,i)=>n==null?"":(values[i-1]==null?"M":"L")+(i*11)+" "+(25-n*.23)).join("");
    if (!path.includes("L")) return "—";
    return `<svg width="67" height="26" viewBox="0 0 67 26" aria-label="最近快照 ${values.map(fmt).join("，")}" role="img"><path d="${path}" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" fill="none"/></svg>`;
  }

  function rank() {
    $("leaders").textContent=(mode==="concept"?"概念":"行业")+" · 最近快照热度第一名";
    $("rotation").innerHTML=data.rotation.map(item=>{
      const top=item[mode];
      return `<button data-snapshot="${item.date}" ${top?'data-leader="'+esc(top.key)+'"':'disabled'}><small>${item.date.slice(5)}</small><b>${top?esc(top.name):"—"}</b>${fmt(top?.score)}</button>`;
    }).join("");
    const stock=list==="stocks", rows=stock?data.stocks:boards();
    tabs("list","list",list);
    $("all").hidden=rows.length<=7;
    $("all").textContent=expanded?"收起":"全部 "+rows.length+" →";
    const html=rows.slice(0,expanded?rows.length:7).map((r,i)=>{
      const active=r.key===selected;
      return `<tr class="${active?"active":""}"><td><button data-key="${esc(r.key)}" aria-pressed="${active}"><span>${i+1}</span>${esc(r.name)}</button></td>
        <td><button data-key="${esc(r.key)}" aria-label="查看${esc(r.name)}评分"><i style="--percent:${r.score??0}%"></i>${fmt(r.score)}</button></td>
        <td class="${tone(r.change)}">${pct(r.change)}</td><td>${r.up??"—"}</td><td class="heat-spark">${spark(r.trend)}</td><td>${r.weight}%</td></tr>`;
    }).join("");
    $("ranking").innerHTML=html?`<table><thead><tr><th>${stock?"个股":mode==="concept"?"概念":"行业"}</th><th>热度</th><th>涨跌幅</th><th>涨停池</th><th class="heat-spark">走势</th><th>有效权重</th></tr></thead><tbody>${html}</tbody></table>`:
      empty("没有可用的排名记录。");
  }

  function limitTag(r) {
    if (r.limit_status === "limit_up") return `<span class="heat-limit-tag limit_up">${r.lbc >= 2 ? r.lbc + "连板" : "首板"}</span>`;
    if (r.limit_status === "broken") return `<span class="heat-limit-tag broken">炸板${r.zbc ? " " + r.zbc + "次" : ""}</span>`;
    if (r.limit_status === "limit_down") return '<span class="heat-limit-tag limit_down">跌停</span>';
    return "";
  }

  function rolePills(r) {
    if (!r.roles || !r.roles.length) return '<span class="heat-muted">—</span>';
    return r.roles.map(role =>
      `<button type="button" class="heat-role-pill ${esc(role.code)}" data-role-why="${esc(r.name + " · " + role.label + "：" + role.reason)}" aria-expanded="${activeRoleWhy === (r.name + " · " + role.label + "：" + role.reason)}">${esc(role.label)}</button>`
    ).join(" ");
  }

  function selectDay(day) {
    const item=series.items.find(r=>r.date===day);
    if (!item) return;
    current=day;
    $("day").value=day;
    for (const b of $("points").children) pressed(b,b.dataset.day===day);
    $("score").innerHTML=`<b>${esc(series.name)}</b><span class="heat-badge">${item.weight==null?"未收录":"有效权重 "+item.weight+"%"}</span><strong>${fmt(item.score)}</strong> / 100`;
    $("related").replaceChildren();
    if (!item.parts.length) {
      $("reasons").innerHTML=empty("此快照未收录该对象，没有可用分值。");
      return;
    }
    const previous=series.items[series.items.indexOf(item)-1];
    const comparable=previous?.score!=null && item.score!=null &&
      previous.parts.every((p,i)=>(p.raw==null)===(item.parts[i].raw==null));
    const change=comparable?item.score-previous.score:null;
    const best=item.parts.filter(p=>p.points!=null).sort((a,b)=>b.points-a.points)[0];
    if (best) {
      const delta=comparable?"较 "+previous.date.slice(5)+" "+(change>0?"+":"")+fmt(change)+" 分":"";
      $("score").insertAdjacentHTML("beforeend",`<small class="heat-change">贡献最高　${best.name} ${fmt(best.points)} 分<span class="${tone(change)}">${delta}</span></small>`);
    }
    const body=item.parts.map((p,i)=>`<tr><td><button data-part="${i}" aria-expanded="false" aria-controls="why-${i}"><span>＋</span>${esc(p.name)}</button></td>
      <td>${fmt(p.raw)}</td><td>${p.weight}%</td><td>${fmt(p.points)}</td></tr>
      <tr hidden class="explain" id="why-${i}"><td colspan="4">${esc(p.reason)} ${p.points==null?"未计分。":fmt(p.raw)+" × "+p.weight+" ÷ "+item.weight+" ≈ "+fmt(p.points)+" 分"}</td></tr>`).join("");
    $("reasons").innerHTML=`<table><thead><tr><th>评分维度</th><th>原始分</th><th>权重</th><th>加权得分</th></tr></thead><tbody>${body}</tbody></table>`+
      (item.weight===100?"":empty(item.score==null?"必要指标不足，暂不评分。":"缺少的维度不计分，按有效权重折算。"));
    for (const i of opened) {
      const link=$("reasons").querySelector('[data-part="'+i+'"]');
      if (link) {
        link.setAttribute("aria-expanded","true");
        link.querySelector("span").textContent="−";
        document.getElementById("why-"+i).hidden=false;
      }
    }
    if (selected==="market") $("related").innerHTML='<span>等权市场样本</span>';
    else if (/^[0-9]{6}$/.test(selected)) $("related").innerHTML=demo?"模拟个股":`<a href="/stocks/${selected}">个股研究 ↗</a>`;
    else $("related").innerHTML='<button id="heat-open">当日成分与领涨股 →</button>';
    if (day!==data.meta.date) $("related").insertAdjacentHTML("beforeend",'<button id="heat-jump">回看当天全市场</button>');
  }

  function draw() {
    if (!series) return;
    tabs("range","range",range);
    const first=Date.parse(data.meta.date)-(range-1)*86400000;
    const rows=series.items.filter(r=>Date.parse(r.date)>=first);
    options($("day"),rows.map(r=>r.date));
    $("title").textContent=series.name+(selected==="market"?"走势":" · 热度");
    $("points").innerHTML=rows.slice(-7).map(r=>`<button data-day="${r.date}"><small>${r.date.slice(5)}</small>${fmt(r.score)}</button>`).join("");
    chart=window.WorkbenchCharts.draw($("chart"),rows,"date",
      [{key:"score",label:series.name+"热度",area:true,color:"#377aff",format:fmt}],
      {title:series.name+"热度分",axisFormatter:fmt,onSelect:selectDay,resetOnEscape:true});
    selectDay(rows.some(r=>r.date===current)?current:data.meta.date);
    if(current!==data.meta.date) chart?.select(current);
  }

  async function inspect(key,scroll=false) {
    const ticket=++detailRevision;
    $("trend").setAttribute("aria-busy","true");
    $("error").textContent="";
    try {
      const result=await request("/history",{key,day:data.meta.date});
      if (ticket!==detailRevision) return;
      selected=key;
      series=result;
      current=data.meta.date;
      draw();
      for (const el of document.querySelectorAll(".heat [data-key]")) {
        pressed(el,el.dataset.key===key);
        el.closest("tr")?.classList.toggle("active",el.dataset.key===key);
      }
      if (scroll) $("trend").scrollIntoView({block:"nearest"});
    } catch(e) {
      if(ticket===detailRevision) $("error").textContent=e.message;
    } finally {
      if(ticket===detailRevision) $("trend").removeAttribute("aria-busy");
    }
  }

  function renderSentimentLine(sent) {
    const el = $("sentiment-line");
    if (!sent) { el.hidden = true; return; }
    el.hidden = false;
    const pieces = [
      sent.score != null ? `赚钱效应 ${fmt(sent.score)}（有效权重 ${sent.weight}%）` : "赚钱效应暂缺",
      sent.enthusiasm?.score != null ? "热情度 "+fmt(sent.enthusiasm.score) : "热情度暂缺",
      sent.enthusiasm?.quadrant,
      sent.seal_rate != null ? `封板率 ${fmt(sent.seal_rate)}%` : null,
      sent.zb_count != null ? `炸板 ${count(sent.zb_count)} 家` : null,
      sent.yesterday_zt_change != null ? `昨日涨停均涨 ${pct(sent.yesterday_zt_change)}` : null,
      sent.max_lbc != null ? `最高 ${sent.max_lbc} 连板` : null,
    ].filter(Boolean).join(" · ");
    el.innerHTML = esc(pieces) + '　<button type="button" data-jump-view="sentiment">查看情绪温度计 →</button>';
  }

  let attentionRows = [], showAllAttention = false;
  const multiple = n => n == null ? "—" : fmt(n)+"×";
  const share = n => n == null ? "—" : fmt(100*n)+"%";

  function renderAttention(a) {
    const outlook = {
      "亢奋":"赚钱效应和市场关注都较高。",
      "冰点":"赚钱效应偏弱，市场关注也较低。",
      "温和上行":"赚钱效应较强，市场关注仍偏低。",
      "恐慌 / 分歧":"市场讨论活跃，赚钱效应偏弱。"
    };
    $("att-badge").textContent = a.quadrant || (a.score!=null ? "已评分" : a.parts ? "样本或权重不足" : "未记录");
    $("att-summary").textContent = a.quadrant ? a.quadrant+" · "+outlook[a.quadrant] :
      a.score!=null ? "缺少赚钱效应分，暂不判断市场状态。" : a.note;
    $("att-score").innerHTML = '<strong>'+fmt(a.score)+'</strong><span>/ 100</span>'+
      (a.parts ? '<span>有效权重 '+count(a.weight)+'%</span>' : "");
    const parts = (a.parts || []).map(p => {
      const isRatio = ["popular","turnover"].includes(p.key);
      const value = isRatio && p.value!=null ? fmt(p.value)+"%" : count(p.value);
      return `<tr><td>${esc(p.name)}<small>${esc(p.reason || "参考 "+p.samples+" 次")}</small></td>
        <td>${value}</td><td>${fmt(p.raw)}</td><td>${p.weight}%</td><td>${fmt(p.points)}</td></tr>`;
    }).join("");
    $("att-parts").innerHTML = parts ? `<table><thead><tr><th>指标</th><th>原始值</th><th>分位</th><th>权重</th><th>贡献</th></tr></thead><tbody>${parts}</tbody></table>` : empty(a.note);
    $("att-warning").textContent = (a.warnings||[]).join(" · ");
    $("att-warning").hidden = !a.warnings?.length;
    const sources = (a.sources||[]).map(s => s.label+" "+ (s.count==null?"未采集":count(s.count)+" 条")+" · "+s.observed.slice(11,19));
    if(a.rank_time) sources.unshift("东财人气 · "+a.rank_time.slice(11,19));
    $("att-sources").textContent = sources.join("　");
    renderAttentionBoards();
  }

  function renderAttentionBoards() {
    const key = $("att-sort").value;
    const rows = attentionRows.slice().sort((a,b)=>(b[key]??-1)-(a[key]??-1));
    $("att-more").hidden = rows.length<=10;
    $("att-more").textContent = showAllAttention ? "收起" : "展开全部 "+rows.length+" 个板块";
    const body = (showAllAttention ? rows : rows.slice(0,10)).map(r =>
      `<tr><td><button type="button" data-att="${esc(r.key)}">${esc(r.name)}</button><small>${r.kind==="concept"?"概念":"行业"}</small></td>
        <td>${share(r.share)}</td><td>${share(r.amount_share)}</td><td>${multiple(r.excess)}</td><td>${multiple(r.warming)}</td>
        <td>${count(r.popular)}</td><td>${count(r.surge)}</td><td>${count(r.search)}</td></tr>`).join("");
    $("att-boards").innerHTML = rows.length ? `<table><thead><tr><th>板块 · 点击看成分</th><th>讨论份额</th><th>成交份额</th><th>超额讨论</th><th>升温倍数</th><th>人气</th><th>飙升</th><th>热搜</th></tr></thead><tbody>${body}</tbody></table>` : empty("该日未记录板块关注数据。");
  }

  function attentionValues(r) {
    const a = r.attention || {};
    return [["七日讨论",count(a.tweet7d)],["新增关注",count(a.follow7d)],["飙升排名",a.surge!=null?"#"+a.surge:"—"],["热搜热度",count(a.search)],["关注指数",count(a.focus)]];
  }

  // ---- Boards (cold/hot/rising/falling + quadrant + inline members) ----
  function renderQuadrant(res) {
    const pts = res.quadrants || [];
    const counts = res.quadrant_counts || {};
    $("quadrant-summary").innerHTML = ["leading","resilient","distribution","weak"].map(q =>
      `<button type="button" class="heat-qsum-btn" data-qfilter="${q}" aria-pressed="${qFilter===q}">`+
      `<span class="heat-qbadge ${q}">${QLABEL[q]}</span><strong>${counts[q] ?? 0}</strong></button>`
    ).join("");
    if (!pts.length) {
      $("quadrant").innerHTML = empty("暂无足够的板块分值与超额收益绘制四象限。");
      return;
    }
    const maxAbs = Math.max(2, ...pts.map(p => Math.abs(p.excess || 0)));
    const cap = Math.min(8, Math.ceil(maxAbs));
    const W = 380, H = 230, pad = {l:34, r:14, t:18, b:24};
    const xOf = s => pad.l + (Math.max(0, Math.min(100, s)) / 100) * (W - pad.l - pad.r);
    const yOf = e => pad.t + (1 - (Math.max(-cap, Math.min(cap, e)) + cap) / (2 * cap)) * (H - pad.t - pad.b);
    const mx = xOf(50), my = yOf(0);
    const dots = pts
      .filter(p => !qFilter || p.quadrant === qFilter)
      .map(p => {
        const cx = xOf(p.score).toFixed(1), cy = yOf(p.excess).toFixed(1);
        const active = p.key === boardsSelected;
        const r = active ? 6.5 : (p.has_detail ? 4.5 : 3.4);
        const col = QCOLOR[p.quadrant] || "#64748b";
        return `<circle class="q-dot" data-bpick="${esc(p.key)}" cx="${cx}" cy="${cy}" r="${r}" fill="${col}" fill-opacity="${active?1:0.72}" stroke="${active?'#111827':'white'}" stroke-width="${active?2:1}"><title>${esc(p.name)}｜热度 ${fmt(p.score)}｜超额 ${pct(p.excess)}｜${QLABEL[p.quadrant]||""}</title></circle>`;
      }).join("");
    $("quadrant").innerHTML =
      `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="板块热度与相对强弱四象限散点图">
        <rect x="${pad.l}" y="${pad.t}" width="${W-pad.l-pad.r}" height="${H-pad.t-pad.b}" fill="none" stroke="var(--line-soft)"/>
        <line x1="${mx}" y1="${pad.t}" x2="${mx}" y2="${H-pad.b}" stroke="var(--line)" stroke-dasharray="4 3"/>
        <line x1="${pad.l}" y1="${my}" x2="${W-pad.r}" y2="${my}" stroke="var(--line)" stroke-dasharray="4 3"/>
        <text x="${pad.l+6}" y="${pad.t+13}" font-size="10" fill="var(--accent)">冷门抗跌</text>
        <text x="${W-pad.r-6}" y="${pad.t+13}" font-size="10" text-anchor="end" fill="var(--rise)">领涨热点</text>
        <text x="${pad.l+6}" y="${H-pad.b-6}" font-size="10" fill="var(--fall)">冷门弱势</text>
        <text x="${W-pad.r-6}" y="${H-pad.b-6}" font-size="10" text-anchor="end" fill="#b45309">抛压热点</text>
        <text x="${pad.l}" y="${H-6}" font-size="10" fill="var(--muted)">0</text>
        <text x="${mx}" y="${H-6}" font-size="10" text-anchor="middle" fill="var(--muted)">热度 50</text>
        <text x="${W-pad.r}" y="${H-6}" font-size="10" text-anchor="end" fill="var(--muted)">100</text>
        <text x="${pad.l-4}" y="${pad.t+6}" font-size="10" text-anchor="end" fill="var(--muted)">+${cap}%</text>
        <text x="${pad.l-4}" y="${my+3}" font-size="10" text-anchor="end" fill="var(--muted)">0</text>
        <text x="${pad.l-4}" y="${H-pad.b}" font-size="10" text-anchor="end" fill="var(--muted)">−${cap}%</text>
        ${dots}
      </svg>`;
  }

  function renderBoardsTable() {
    if (!boardsData) return;
    tabs("bkind","bkind",bkind);
    tabs("bsort","bsort",bsort);
    $("stat-wrap").hidden = bkind !== "concept";
    $("stat").checked = bstat;
    $("stat-note").textContent = boardsData.stat_hidden > 0 ? `（已隐藏 ${boardsData.stat_hidden} 个）` : "";
    const warns = boardsData.warnings || [];
    $("boards-warn").hidden = !warns.length;
    $("boards-warn").textContent = warns.join(" · ");
    const sortTitle = {hot:"最热", cold:"最冷", rising:"升温最快", falling:"降温最快"}[bsort];
    $("boards-title").textContent = `${bkind === "concept" ? "概念" : "行业"} · ${sortTitle}`;
    let rows = boardsData.items || [];
    if (qFilter) rows = rows.filter(r => r.quadrant === qFilter);
    $("boards-count").textContent = `共 ${rows.length} 个` + (qFilter ? ` · 筛选：${QLABEL[qFilter]}` : "");
    const limit = bExpanded ? rows.length : 15;
    $("boards-more").hidden = rows.length <= 15;
    $("boards-more").textContent = bExpanded ? "收起" : `展开全部 ${rows.length} 个`;
    if (!rows.length) {
      $("boards-table").innerHTML = empty(
        (bsort === "rising" || bsort === "falling")
          ? "需要至少 2 次历史快照才能计算升温/降温，当前积累中。"
          : "当前筛选条件下没有板块记录。"
      );
      return;
    }
    const html = rows.slice(0, limit).map((r, idx) => {
      const active = r.key === boardsSelected;
      const leaderTxt = r.leader_name
        ? `${esc(r.leader_name)} <span class="${tone(r.leader_change)}">${pct(r.leader_change)}</span>`
        : "—";
      const qBadge = r.quadrant ? `<span class="heat-qbadge ${r.quadrant}">${QLABEL[r.quadrant]}</span>` : "—";
      return `<tr class="${active?"active":""}${r.is_stat?" is-stat":""}">
        <td><button type="button" class="board-pick" data-bpick="${esc(r.key)}" aria-pressed="${active}"><span class="idx">${idx+1}</span>${esc(r.name)}</button></td>
        <td>${fmt(r.score)}</td>
        <td class="${tone(r.change)}">${pct(r.change)}</td>
        <td class="${tone(r.excess)} col-hide-sm">${signed(r.excess)}</td>
        <td class="${tone(r.delta5)}">${r.delta5==null?"积累中":signed(r.delta5)}</td>
        <td class="col-hide-sm">${r.streak==null?"—":(r.streak>0?r.streak+" 天":"0")}</td>
        <td>${qBadge}</td>
        <td class="col-hide-sm">${leaderTxt}</td>
      </tr>`;
    }).join("");
    $("boards-table").innerHTML = `<table><thead><tr>
      <th>板块</th><th>热度</th><th>涨跌幅</th><th class="col-hide-sm">超额(pp)</th><th>较5日均</th><th class="col-hide-sm">连榜</th><th>象限</th><th class="col-hide-sm">领涨股</th>
    </tr></thead><tbody>${html}</tbody></table>`;
  }

  function sortedMembers(rows) {
    const modeKey = $("member-sort").value;
    const copy = rows.slice();
    if (modeKey === "tweet7d") copy.sort((a,b)=>(b.attention?.tweet7d??-1)-(a.attention?.tweet7d??-1));
    else if (modeKey === "amount") copy.sort((a,b) => (b.amount||0) - (a.amount||0));
    else if (modeKey === "fbt") copy.sort((a,b) => (a.fbt||"99:99:99").localeCompare(b.fbt||"99:99:99") || b.change - a.change);
    else if (modeKey === "rank") copy.sort((a,b) => (a.rank??99999) - (b.rank??99999) || b.change - a.change);
    else copy.sort((a,b) => b.change - a.change);
    return copy;
  }

  function renderSideMembers() {
    if (!boardsSelected) {
      $("side-title").textContent = "成分股与角色";
      $("side-members").innerHTML = empty("点击左侧或四象限中的板块查看成分股与角色。");
      return;
    }
    const row = (boardsData?.items || []).find(r => r.key === boardsSelected);
    $("side-title").textContent = (row ? row.name : boardsSelected) + " · 成分股";
    if (!boardsMembers.length) {
      $("side-members").innerHTML = empty("该板块今日未拉取成分明细（冷热榜仅对热门前 30 与冷门后 10 采集成分）。");
      return;
    }
    const rows = sortedMembers(boardsMembers);
    const whyBox = activeRoleWhy ? `<p class="heat-role-why" role="status">${esc(activeRoleWhy)} <button type="button" data-close-why="1">收起</button></p>` : "";
    $("side-members").innerHTML = whyBox + memberTable(rows, false);
  }

  function memberTable(rows, modal) {
    const role = r => modal ? esc(r.role||"—") : rolePills(r);
    const tableBody = rows.map(r => {
      const link = demo ? esc(r.name) : `<a href="/stocks/${encodeURIComponent(r.key)}">${esc(r.name)} ↗</a>`;
      return `<tr>
        <td>${link} <small class="heat-muted">${esc(r.key)}</small>${limitTag(r)}</td>
        <td>${role(r)}</td>
        <td class="${tone(r.change)}">${pct(r.change)}</td>
        <td>${money(r.amount)}</td>
        <td>${esc(r.fbt || "—")}</td>
        <td>${r.rank != null ? "#" + r.rank : "—"}</td>
        <td>${fmt(r.score)}</td>
        ${attentionValues(r).map(([,v])=>`<td>${v}</td>`).join("")}
      </tr>`;
    }).join("");
    const cards = rows.map(r => {
      const link = demo ? `<b>${esc(r.name)}</b>` : `<a href="/stocks/${encodeURIComponent(r.key)}"><b>${esc(r.name)} ↗</b></a>`;
      return `<article class="heat-member-card">
        <div class="heat-member-card-top"><span>${link} <small class="heat-muted">${esc(r.key)}</small>${limitTag(r)}</span><strong class="${tone(r.change)}">${pct(r.change)}</strong></div>
        <div>${role(r)}</div>
        <div class="heat-member-card-meta"><span>成交 ${money(r.amount)}</span><span>封板 ${esc(r.fbt||"—")}</span><span>人气 ${r.rank!=null?"#"+r.rank:"—"}</span><span>热度 ${fmt(r.score)}</span></div>
        <div class="heat-member-card-meta">${attentionValues(r).map(([k,v])=>`<span>${k} ${v}</span>`).join("")}</div>
      </article>`;
    }).join("");
    return '<p class="heat-note">— 表示未上榜或未采集。关注指数来自东财千股千评。</p>' +
      `<div class="heat-member-table-wrap"><table><thead><tr><th>股票</th><th>角色</th><th>涨跌幅</th><th>成交额</th><th>首封</th><th>人气</th><th>热度</th>${attentionValues({}).map(([k])=>`<th>${k}</th>`).join("")}</tr></thead><tbody>${tableBody}</tbody></table></div>` +
      `<div class="heat-member-cards">${cards}</div>`;
  }

  async function pickBoard(key) {
    boardsSelected = key;
    activeRoleWhy = "";
    renderBoardsTable();
    if (boardsData) renderQuadrant(boardsData);
    const ticket = ++sideMemberRevision;
    $("side-members").innerHTML = empty("读取成分…");
    try {
      const rows = await request("/members", {day: data.meta.date, key});
      if (ticket !== sideMemberRevision) return;
      boardsMembers = rows;
      renderSideMembers();
    } catch {
      if (ticket !== sideMemberRevision) return;
      boardsMembers = [];
      renderSideMembers();
    }
  }

  async function loadBoards() {
    if (!data) return;
    const ticket = ++boardsRevision;
    $("boards-table").innerHTML = empty("读取板块排行…");
    try {
      const res = await request("/boards", {
        day: data.meta.date, kind: bkind, sort: bsort, stat: bstat ? "true" : "false"
      });
      if (ticket !== boardsRevision) return;
      boardsData = res;
      renderBoardsTable();
      renderQuadrant(res);
      const firstDetail = (res.items || []).find(r => r.has_detail);
      if (firstDetail && (!boardsSelected || !res.items.some(r => r.key === boardsSelected))) {
        await pickBoard(firstDetail.key);
      } else if (boardsSelected) {
        await pickBoard(boardsSelected);
      } else {
        boardsMembers = [];
        renderSideMembers();
      }
    } catch(e) {
      if (ticket === boardsRevision) $("boards-table").innerHTML = empty(e.message);
    }
  }

  // ---- Sentiment Thermometer tab ----
  function renderOpinion({vote,forum},prefix="") {
    const stamp = r => demo ? "模拟数据" : "北京时间 "+esc(r.observed?.slice(11,19));
    const missing = r => empty(r?.error || (prefix ? "该日未采集。" : "该收盘日未采集。独立舆情请在上方单独查看。"));
    const bar = (up,down,total) => total ? `<div class="opinion-bar" aria-hidden="true"><i style="width:${100*up/total}%"></i><i style="width:${100*down/total}%"></i></div>` : "";
    $(prefix+"vote").innerHTML = vote?.status==="ready" ?
      `<div class="opinion-line"><b class="up">看涨 ${count(vote.up)} 票</b><b class="down">看跌 ${count(vote.down)} 票</b></div>
      ${bar(vote.up,vote.down,vote.total)}
      <p>${vote.total ? "看涨占比 "+fmt(vote.up_pct)+"% · 共 "+count(vote.total)+" 票" : "今日暂无投票，占比暂缺"}</p>
      ${prefix?"":`<small>百度股市通 · ${stamp(vote)}</small>`}` : missing(vote);
    $(prefix+"forum").innerHTML = forum?.count ?
      `<div class="opinion-line"><b class="up">看多 ${count(forum.bullish)}</b><b>中性 ${count(forum.neutral)}</b><b class="down">看空 ${count(forum.bearish)}</b></div>
      ${bar(forum.bullish,forum.bearish,forum.posts)}
      <p>${count(forum.posts)} 篇 · 阅读 ${count(forum.reads)} · 评论 ${count(forum.comments)}</p>
      <small>东财股吧 · 覆盖 ${count(forum.count)}/${count(forum.target)} 只${prefix?"":" · "+stamp(forum)}</small>
      ${forum.error ? empty("部分未采集 · "+forum.error) : ""}` : missing(forum);
  }

  function renderSentimentTab() {
    if (!sentData) return;
    const s = sentData;
    renderAttention(s.enthusiasm);
    renderOpinion(s);
    $("sent-badge").textContent = s.weight != null ? `有效权重 ${s.weight}%` : "数据不足";
    $("sent-score").innerHTML = `<strong>${fmt(s.score)}</strong><span class="heat-muted">/ 100</span>`;
    $("sent-summary").textContent = s.summary || "暂无摘要";
    const metrics = [
      ["上涨家数", count(s.adv), "up"],
      ["下跌家数", count(s.dec), "down"],
      ["涨停池", count(s.up_count), "up"],
      ["跌停池", count(s.down_count), "down"],
      ["炸板池", count(s.zb_count), ""],
      ["封板率", s.seal_rate != null ? fmt(s.seal_rate) + "%" : "—", ""],
      ["最高连板", s.max_lbc != null ? s.max_lbc + " 板" : "—", s.max_lbc >= 3 ? "up" : ""],
      ["昨日涨停均涨", s.yesterday_zt_change != null ? pct(s.yesterday_zt_change) : "—", tone(s.yesterday_zt_change)],
    ];
    $("sent-metrics").innerHTML = metrics.map(([lbl,val,cls]) =>
      `<div><span>${lbl}</span><strong class="${cls}">${val}</strong></div>`
    ).join("");
    const body = (s.parts || []).map((p,i) => `<tr>
      <td><button type="button" data-spart="${i}" aria-expanded="false" aria-controls="swhy-${i}"><span>＋</span>${esc(p.name)}</button></td>
      <td>${fmt(p.raw)}</td><td>${p.weight}%</td><td>${fmt(p.points)}</td></tr>
      <tr hidden class="explain" id="swhy-${i}"><td colspan="4">${esc(p.reason)} ${p.points==null?"未计分。":fmt(p.raw)+" × "+p.weight+" ÷ "+s.weight+" ≈ "+fmt(p.points)+" 分"}</td></tr>`
    ).join("");
    $("sent-reasons").innerHTML = body
      ? `<table><thead><tr><th>维度</th><th>原始分</th><th>权重</th><th>贡献</th></tr></thead><tbody>${body}</tbody></table>`
      : empty("暂无子项明细。");
    for (const i of sentOpened) {
      const btn = $("sent-reasons").querySelector(`[data-spart="${i}"]`);
      if (btn) {
        btn.setAttribute("aria-expanded","true");
        btn.querySelector("span").textContent = "−";
        document.getElementById("swhy-" + i).hidden = false;
      }
    }
    const warns = (s.meta?.warnings) || [];
    $("sent-warn").hidden = !warns.length;
    $("sent-warn").textContent = warns.join(" · ");
  }

  function drawSentChart() {
    if (!sentHistory || !data) return;
    tabs("sent-range","srange",sentRange);
    const first = Date.parse(data.meta.date) - (sentRange - 1) * 86400000;
    const rows = (sentHistory.items || []).filter(r => Date.parse(r.date) >= first);
    if (!rows.length) {
      $("sent-chart").innerHTML = empty("暂无历史情绪快照。");
      return;
    }
    sentChart = window.WorkbenchCharts.draw(
      $("sent-chart"), rows, "date",
      [{key:"score", label:"赚钱效应", color:"#dc394a", format:fmt},
       {key:"enthusiasm",label:"热情度",color:"#397ce5",format:fmt}],
      {title:"赚钱效应与热情度走势", axisFormatter:fmt}
    );
  }

  async function loadSentiment() {
    if (!data) return;
    const ticket = ++sentRevision;
    try {
      const [detail, hist, attention] = await Promise.all([
        apiFetch("/api/v1/market-sentiment", {day: data.meta.date}),
        apiFetch("/api/v1/market-sentiment/history", {day: data.meta.date, days: 90}),
        apiFetch("/api/v1/market-attention/boards", {day:data.meta.date}).catch(e=>({items:[],error:e.message})),
      ]);
      if (ticket !== sentRevision) return;
      sentData = detail;
      sentHistory = hist;
      attentionRows = attention.items;
      renderSentimentLine(detail);
      renderSentimentTab();
      if (attention.error) $("att-boards").textContent=attention.error;
      if (view === "sentiment") drawSentChart();
    } catch(e) {
      if (ticket === sentRevision) $("sent-summary").textContent = e.message;
    }
  }

  async function load(day="",key="market") {
    const ticket=++revision;
    detailRevision++;
    sumRevision++;
    $("error").textContent="";
    $("date").disabled=true;
    $("data").inert=true;
    clearResearchSummary("读取中…");
    try {
      const result=await request("",day?{day}:{});
      if (ticket!==revision) return;
      detailRevision++;
      $("empty").hidden=!!result.dates.length;
      $("data").hidden=$("date").hidden=!result.dates.length;
      if (!result.dates.length) return;
      data=result;
      sentRevision++; boardsRevision++; sideMemberRevision++;
      showAllAttention=false;
      $("sentiment-line").hidden=true;
      window.WorkbenchCharts.clear($("sent-chart"));
      for(const id of ["vote","forum","sent-summary","sent-score","sent-badge","sent-metrics","sent-reasons","sent-warn","att-score","att-summary","att-badge","att-parts","att-warning","att-boards","att-sources"]) $(id).replaceChildren();
      $("att-more").hidden=true;
      $("sent-warn").hidden=$("att-warning").hidden=true;
      attentionRows=[];
      series=chart=current=null;
      boardsData=null; boardsMembers=[]; boardsSelected="";
      sentData=null; sentHistory=null; activeRoleWhy="";
      selected="market";
      window.WorkbenchCharts.clear($("chart"));
      for(const id of ["points","day","score","reasons","related"]) $(id).replaceChildren();
      $("title").textContent="读取走势…";
      options($("date"),data.dates);
      $("date").value=data.meta.date;
      if(!boards().length) mode=mode==="concept"?"industry":"concept";
      summary();map();rank();
      syncResearchLinks(data.meta.date);
      loadResearchSummary(data.meta.date);
      await inspect(key);
      loadSentiment();
      loadBoards();
    } catch(e) {
      if(ticket===revision) {
        sumRevision++;
        $("error").textContent=e.message;
        clearResearchSummary("不可用（请求失败）");
        if ($("strip")) $("strip").replaceChildren();
        if(data) $("date").value=data.meta.date;
      }
    } finally { if(ticket===revision) { $("date").disabled=false; $("data").inert=false; $("trend").removeAttribute("aria-busy"); } }
  }

  function linkWithState(path, day) {
    const q = new URLSearchParams();
    if (demo) q.set("demo", "true");
    if (day) q.set("day", day);
    const qs = q.toString();
    return qs ? `${path}?${qs}` : path;
  }

  function syncResearchLinks(day) {
    const map = [
      ["card-relay", "/market/heat/relay"],
      ["card-breadth", "/market/heat/breadth"],
      ["card-cycle", "/market/heat/cycle"],
      ["card-quality", "/market/heat/quality"],
      ["behavior-link", "/market/heat/behavior"],
      ["study-link", "/research/market-sentiment"],
      ["sources-link", "/market/heat/sources"],
    ];
    for (const [id, path] of map) {
      if ($(id)) $(id).href = linkWithState(path, day);
    }
  }

  function clearResearchSummary(subText) {
    for (const id of ["sum-relay","sum-breadth","sum-cycle","sum-quality"]) {
      if ($(id)) $(id).textContent = "—";
    }
    for (const id of ["sum-relay-sub","sum-breadth-sub","sum-cycle-sub","sum-quality-sub"]) {
      if ($(id)) $(id).textContent = subText;
    }
  }

  let sumRevision = 0;
  async function loadResearchSummary(day) {
    const ticket = ++sumRevision;
    if (!$("research-strip")) return;
    clearResearchSummary("读取中…");
    try {
      const s = await request("/summary", day ? {day} : {});
      if (ticket !== sumRevision) return;
      const r = s.relay || {}, b = s.breadth || {}, c = s.cycle || {}, q = s.quality || {};
      if (r.status === "unavailable") {
        $("sum-relay").textContent = "—";
        $("sum-relay-sub").textContent = `所选日期无数据 · ${r.requested_date || day || "—"}`;
      } else {
        $("sum-relay").textContent = r.one_to_two_rate != null ? `一进二 ${r.one_to_two_rate.toFixed(1)}%` : (r.max_height != null ? `最高 ${r.max_height} 板` : "—");
        const rDate = `实际日期 ${r.date || "—"}`;
        $("sum-relay-sub").textContent = r.conflicts
          ? `冲突 ${r.conflicts} 条 · ${rDate}`
          : (r.one_to_two_den != null ? `${r.one_to_two_num}/${r.one_to_two_den} · ${rDate}` : `待相邻交易日 · ${rDate}`);
      }
      if (b.status === "unavailable") {
        $("sum-breadth").textContent = "—";
        $("sum-breadth-sub").textContent = `所选日期无数据 · ${b.requested_date || day || "—"}`;
      } else if (b.status === "insufficient_sample" || b.coverage_status === "insufficient_sample") {
        const covTxt = b.coverage != null ? `覆盖 ${b.coverage.toFixed(1)}%` : "覆盖不足";
        const frac = b.ma20_den != null && b.target_count != null ? `${b.ma20_den}/${b.target_count} 只 · ` : "";
        $("sum-breadth").textContent = "样本不足";
        $("sum-breadth-sub").textContent = `${frac}${covTxt}（<70%） · 实际日期 ${b.date || "—"}`;
      } else {
        $("sum-breadth").textContent = b.ma20_rate != null ? `MA20 ${b.ma20_rate.toFixed(1)}%` : "—";
        const bDate = `实际日期 ${b.date || "—"}`;
        const lowWarn = b.coverage_status === "low_coverage" && b.coverage != null ? ` · 覆盖不足 ${b.coverage.toFixed(1)}%` : "";
        $("sum-breadth-sub").textContent = b.ma20_den != null && b.ma20_den > 0
          ? `${b.ma20_num}/${b.ma20_den}${lowWarn} · ${bDate}`
          : `${b.reason ? "暂不可用" : "待本地 qfq 日线"} · ${bDate}`;
      }
      if (c.status === "unavailable") {
        $("sum-cycle").textContent = "—";
        $("sum-cycle-sub").textContent = `所选日期无数据 · ${c.requested_date || day || "—"}`;
      } else {
        $("sum-cycle").textContent = c.stage || "观察中";
        const cDate = `实际日期 ${c.date || "—"}`;
        $("sum-cycle-sub").textContent = c.temp_h != null
          ? `H=${c.temp_h.toFixed(1)} · ${cDate}`
          : `${c.calendar_verified ? "预热/缺口" : "日历缺失·暂停"} · ${cDate}`;
      }
      const qLabelMap = {complete: "完整", partial: "部分", missing: "缺失"};
      const qDiff = Boolean(q.cutoff_differs_from_selected);
      const qTitleEl = $("card-quality")?.querySelector("span.heat-muted");
      if (qTitleEl) {
        qTitleEl.textContent = qDiff ? "最新运维状态 →" : "数据质量 →";
      }
      $("sum-quality").textContent = q.completeness_rate != null ? `完整率 ${q.completeness_rate.toFixed(1)}%` : "日历未知";
      const qCutoff = q.latest_date || q.date;
      const qDate = qCutoff ? ` · 截至 ${qCutoff}` : "";
      const selStatus = qDiff && q.selected_day_status
        ? ` · 所选日：${qLabelMap[q.selected_day_status] || q.selected_day_status}`
        : (qDiff && q.selected_day ? ` · 独立于所选日 ${q.selected_day}` : "");
      $("sum-quality-sub").textContent = q.calendar_known
        ? `${q.complete_count}/${q.expected_count} · 缺 ${q.missing_count}${qDate}${selStatus}`
        : `待同步交易日历${qDate}${selStatus}`;
    } catch {
      if (ticket !== sumRevision) return;
      clearResearchSummary("不可用（请求失败）");
    }
  }

  async function members(key=selected, day=current, name=series.name) {
    const ticket=++memberRevision;
    $("members-title").textContent=name+" · "+day;
    $("members").innerHTML=empty("读取成分…");
    $("dialog").showModal();
    try {
      const rows=await request("/members",{day,key});
      if (ticket!==memberRevision) return;
      $("members").innerHTML=memberTable(rows,true);
    } catch(e){if(ticket===memberRevision) $("members").textContent=e.message;}
  }

  $("date").onchange=()=>load($("date").value);
  $("day").onchange=()=>{selectDay($("day").value);chart?.select(current);};
  $("att-sort").onchange=renderAttentionBoards;
  $("member-sort").onchange=renderSideMembers;
  $("stat").onchange=()=>{bstat=$("stat").checked;bExpanded=false;loadBoards();};

  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && activeRoleWhy) {
      activeRoleWhy = "";
      renderSideMembers();
    }
  });

  $("data").onclick=e=>{
    const dot = e.target.closest("[data-bpick]");
    if (dot && !e.target.closest("button")) {
      pickBoard(dot.getAttribute("data-bpick"));
      return;
    }
    const b=e.target.closest("button");
    if (!b) return;
    const d=b.dataset;
    if (d.att) {
      const r=attentionRows.find(item=>item.key===d.att);
      if (r) members(r.key,data.meta.date,r.name);
      return;
    }
    if (b===$("att-more")) { showAllAttention=!showAllAttention; renderAttentionBoards(); return; }
    if (d.view) { setView(d.view); return; }
    if (d.jumpView) { setView(d.jumpView); return; }
    if (d.bkind) { bkind=d.bkind; bExpanded=false; qFilter=""; boardsSelected=""; loadBoards(); return; }
    if (d.bsort) { bsort=d.bsort; bExpanded=false; loadBoards(); return; }
    if (d.qfilter) { qFilter = qFilter === d.qfilter ? "" : d.qfilter; bExpanded=false; renderBoardsTable(); if (boardsData) renderQuadrant(boardsData); return; }
    if (d.bpick) { pickBoard(d.bpick); return; }
    if (b===$("boards-more")) { bExpanded=!bExpanded; renderBoardsTable(); return; }
    if (d.roleWhy) { activeRoleWhy = activeRoleWhy === d.roleWhy ? "" : d.roleWhy; renderSideMembers(); return; }
    if (d.closeWhy) { activeRoleWhy = ""; renderSideMembers(); return; }
    if (d.srange) { sentRange=+d.srange; drawSentChart(); return; }
    if (d.spart!=null) {
      const row=document.getElementById("swhy-"+d.spart);
      row.hidden=!row.hidden;
      if(row.hidden) sentOpened.delete(d.spart); else sentOpened.add(d.spart);
      b.setAttribute("aria-expanded",String(!row.hidden));
      b.querySelector("span").textContent=row.hidden?"＋":"−";
      return;
    }
    if (d.snapshot) {load(d.snapshot,d.leader).then(()=>$("trend").scrollIntoView({block:"nearest"}));return;}
    if (d.key || b===$("market")) inspect(d.key||"market",true);
    if (d.day) {selectDay(d.day);chart?.select(d.day);}
    if (d.range) {range=+d.range;draw();}
    if (d.mode) {mode=d.mode;list="boards";expanded=false;map();rank();inspect("market");}
    if (d.list) {list=d.list;expanded=false;rank();}
    if (b===$("all")) {expanded=!expanded;rank();}
    if (b===$("open")) members();
    if (b===$("jump")) load(current);
    if (d.part!=null) {
      const row=document.getElementById("why-"+d.part);
      row.hidden=!row.hidden;
      if(row.hidden) opened.delete(d.part);
      else opened.add(d.part);
      b.setAttribute("aria-expanded",String(!row.hidden));
      b.querySelector("span").textContent=row.hidden?"＋":"−";
    }
  };

  const liveLabels = {vote:"百度投票",forum:"股吧抽样",snowball:"雪球讨论"};
  let liveRevision = 0;
  function renderLive(record) {
    const {day, dates, today, sources} = record;
    options($("live-day"), [...new Set([...dates,today,day])].sort());
    $("live-day").hidden = false;
    $("live-day").value = day;
    renderOpinion(sources,"live-");
    const snow = sources.snowball;
    $("live-snowball").innerHTML = snow?.status === "ready"
      ? '<div class="opinion-line"><b>'+count(snow.discussions)+' 次讨论</b></div><p>近七日讨论榜前 '+count(snow.count)+' 只合计</p>'
      : empty(snow?.error || "该日未采集。");
    for (const kind of Object.keys(liveLabels)) {
      const row = sources[kind];
      if (!row) continue;
      const node = $("live-"+kind);
      const note = (text,warning=false) => {
        const line = document.createElement("small");
        line.textContent = text;
        if (warning) line.className = "live-warning";
        node.append(line);
      };
      if (row.snapshot_day) note("选股依据 "+row.snapshot_day+" · "+row.method);
      if (row.observed) note((row.status==="failed"?"尝试于 ":"采集于 ")+row.observed.slice(0,19).replace("T"," ")+" 北京时间");
      if (row.last_error) note(row.attempted.slice(11,19)+" 更新未完成，已保留上次结果（"+row.last_error+"）",true);
    }
  }

  async function loadLive(day="") {
    const ticket = ++liveRevision;
    $("live-day").disabled = true;
    $("live-error").textContent = "";
    for (const kind of Object.keys(liveLabels)) $("live-"+kind).textContent="读取中…";
    try {
      const result = await request("/opinion",day ? {day} : {});
      if (ticket === liveRevision) renderLive(result);
    } catch(e) {
      if (ticket !== liveRevision) return;
      for (const kind of Object.keys(liveLabels)) $("live-"+kind).textContent="未能读取";
      $("live-error").textContent=e.message;
    } finally {
      if (ticket === liveRevision) $("live-day").disabled=false;
    }
  }
  function openLive(show) {
    $("live").hidden=!show;
    $("live-toggle").setAttribute("aria-expanded",String(show));
    if (show) loadLive();
  }
  function busy(value) {
    $("refresh").disabled=$("live-run").disabled=value;
    for (const kind of Object.keys(liveLabels)) $("live-"+kind+"-enable").disabled=value;
  }

  let timer, statusRevision=0;
  async function status(start=false) {
    clearTimeout(timer);
    const ticket=++statusRevision;
    busy(true);
    try {
      const job=await request("/status");
      if (ticket!==statusRevision) return;
      const live=job.mode==="opinion";
      $("status").textContent=live ? "" : job.message;
      if(live) {
        $("live-message").textContent=job.message;
        if (!start && job.state==="running") openLive(true);
      }
      if(job.state==="running") {timer=setTimeout(()=>status(true),1800);return;}
      if(start && live) await loadLive(job.day);
      if(start && !live && job.state==="done") await load(job.day);
    } catch(e) {
      $("status").textContent=e.message;
      $("live-message").textContent="状态查询失败，重新打开舆情面板查看已保存结果。";
    }
    if (ticket===statusRevision) busy(false);
  }
  if(!demo) {
    if (window.location.hash === "#heat-live") openLive(true);
    $("live-toggle").onclick=()=>openLive($("live").hidden);
    $("live-link").onclick=()=>{
      openLive(true);
      $("live").scrollIntoView({block:"start"});
      $("live-vote-enable").focus({preventScroll:true});
    };
    $("live-day").onchange=()=>{
      if (!$("live-run").disabled) $("live-message").textContent="";
      loadLive($("live-day").value);
    };
    $("live-run").onclick=async()=>{
      const selected=Object.keys(liveLabels).filter(k=>$("live-"+k+"-enable").checked);
      if(!selected.length) {
        $("live-error").textContent="请先勾选至少一个舆情来源。";
        $("live-vote-enable").focus();
        return;
      }
      const scope=selected.map(k=>liveLabels[k]).join("、");
      const forum=selected.includes("forum") ? " 股吧按最近收盘快照选取最多 20 只股票，没有可用名单时改用成交额前 10 只，仅保留汇总。" : "";
      if(!confirm("确认联网采集今天的"+scope+"？"+forum+" 同日刷新会更新对应的独立舆情记录，不修改收盘快照。")) return;
      busy(true);
      $("live-message").textContent="正在提交…";
      $("live-error").textContent="";
      try {
        const body={confirm:true};
        for (const kind of selected) body[kind]=true;
        await request("/opinion/refresh",{},{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
        for (const kind of selected) $("live-"+kind+"-enable").checked=false;
        await status(true);
      } catch(e) {
        $("live-message").textContent="";
        $("live-error").textContent=e.message;
        busy(false);
      }
    };
    $("refresh").onclick=async()=>{
      const vote=$("vote-enable").checked, forum=$("forum-enable").checked;
      const extra=(vote?" 本次还将读取上证指数今日投票。":"")+(forum?" 本次还将抽样最多 20 只股票的股吧列表，仅保存计数。":"");
      if (!confirm("确认联网读取东方财富当日收盘、全部行业与概念板块、涨跌停/炸板/昨日涨停池、人气榜、飙升榜、千股千评，以及雪球讨论和关注榜、百度热搜？若主接口失败，将尝试腾讯沪深300行情和东方财富数据中心。仅在交易日 15 点后采集，保留已采集数据，可在当天重试失败的关注来源。"+extra)) return;
      busy(true);
      $("status").textContent="正在提交…";
      try {
        await request("/refresh",{},{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({confirm:true,vote,forum})});
        $("vote-enable").checked=$("forum-enable").checked=false;
        await status(true);
      } catch(e) {
        $("status").textContent=e.message;
        busy(false);
      }
    };
    status();
  }
  const initialDay = new URLSearchParams(location.search).get("day") || "";
  load(initialDay);
})();
