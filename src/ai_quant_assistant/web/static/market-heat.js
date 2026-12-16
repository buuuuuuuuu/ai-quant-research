(() => {
  const $ = id => document.getElementById("heat-" + id);
  const demo = document.querySelector("main.heat").dataset.demo === "1";
  const esc = v => String(v).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
  const fmt = n => Number.isFinite(n) ? n.toFixed(2) : "—";
  const pct = n => (n > 0 ? "+" : "") + fmt(n) + "%";
  const tone = n => n > 0 ? "up" : n < 0 ? "down" : "";
  const count = n => n == null ? "—" : n.toLocaleString("zh-CN");
  const money = n => n >= 1e12 ? fmt(n / 1e12) + " 万亿" : fmt(n / 1e8) + " 亿";
  const empty = msg => '<p class="heat-note">' + esc(msg) + '</p>';
  const pressed = (el, active) => el.setAttribute("aria-pressed", String(active));
  const tabs = (id, key, value) => {
    for (const b of $(id).children) pressed(b, b.dataset[key] === String(value));
  };
  function options(el, dates) {
    el.replaceChildren(...dates.slice().reverse().map(d => new Option(d,d)));
  }
  async function request(path, params={}, init={}) {
    const query = new URLSearchParams(params);
    if (demo) query.set("demo","true");
    const response = await fetch("/api/v1/market-heat" + path + "?" + query, {cache:"no-store",...init});
    if (response.status === 401) throw Error("登录已过期，请重新登录。");
    if (!response.headers.get("content-type")?.includes("json")) throw Error("无法读取快照，请稍后重试。");
    const json = await response.json();
    if (!response.ok) throw Error(json.detail || "读取失败");
    return json;
  }
  let data, series, chart, current, mode="concept", list="boards", range=30, expanded=false;
  let selected="market", revision=0, detailRevision=0, memberRevision=0;
  const boards = () => data.boards.filter(r => r.kind===mode);
  function summary() {
    const m=data.market;
    $("strip").innerHTML = '<button data-key="market" aria-label="查看市场情绪评分"><i class="heat-meter" style="--percent:'+
      (m.score ?? 0)+'%"></i><span>市场情绪<strong>'+fmt(m.score)+'</strong></span></button>' +
      [["上涨家数",count(m.adv),"up"],["下跌家数",count(m.dec),"down"],["涨停池",count(m.up),"up"],
       ["跌停池",count(m.down),"down"],["成交额",money(m.amount),""]]
      .map(([label,val,cls])=>`<div><span>${label}</span><strong class="${cls}">${val}</strong></div>`).join("");
    const meta=data.meta;
    $("source").textContent=[meta.source,meta.date,"有效样本 "+count(m.count)+" / "+count(meta.count)+" 家",
      "沪深300 "+pct(meta.benchmark),meta.observed && "采集于 "+meta.observed.slice(11,19)+"（北京时间）",
      ...meta.warnings].filter(Boolean).join("　·　");
  }

  // Split the longest edge near half the total turnover, retaining area ratios.
  function map() {
    if (!data || !$("map").clientWidth) return;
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
  new ResizeObserver(map).observe($("map"));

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

  const opened=new Set();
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
    const body=item.parts.map((p,i)=>`<tr><td><button data-part="${i}" aria-expanded="false" aria-controls="why-${i}"><span>＋</span>${p.name}</button></td>
      <td>${fmt(p.raw)}</td><td>${p.weight}%</td><td>${fmt(p.points)}</td></tr>
      <tr hidden class="explain" id="why-${i}"><td colspan="4">${esc(p.reason)} ${p.points==null?"未计分。":fmt(p.raw)+" × "+p.weight+" ÷ "+item.weight+" ≈ "+fmt(p.points)+" 分"}</td></tr>`).join("");
    $("reasons").innerHTML=`<table><thead><tr><th>评分维度</th><th>原始分</th><th>权重</th><th>加权得分</th></tr></thead><tbody>${body}</tbody></table>`+
      (item.weight===100?"":empty(item.score==null?"必要指标不足，暂不评分。":"缺少的维度不计分，按有效权重折算。"));
    for (const i of opened) {
      const link=$("reasons").querySelector('[data-part="'+i+'"]');
      link.setAttribute("aria-expanded","true");
      link.querySelector("span").textContent="−";
      document.getElementById("why-"+i).hidden=false;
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
  async function load(day="",key="market") {
    const ticket=++revision;
    detailRevision++;
    $("error").textContent="";
    $("date").disabled=true;
    $("data").inert=true;
    try {
      const result=await request("",day?{day}:{});
      if (ticket!==revision) return;
      detailRevision++;
      $("empty").hidden=!!result.dates.length;
      $("data").hidden=$("date").hidden=!result.dates.length;
      if (!result.dates.length) return;
      data=result;
      series=chart=current=null;
      selected="market";
      window.WorkbenchCharts.clear($("chart"));
      for(const id of ["points","day","score","reasons","related"]) $(id).replaceChildren();
      $("title").textContent="读取走势…";
      options($("date"),data.dates);
      $("date").value=data.meta.date;
      if(!boards().length) mode=mode==="concept"?"industry":"concept";
      summary();map();rank();
      await inspect(key);
    } catch(e) {
      if(ticket===revision) {
        $("error").textContent=e.message;
        if(data) $("date").value=data.meta.date;
      }
    } finally { if(ticket===revision) { $("date").disabled=false; $("data").inert=false; $("trend").removeAttribute("aria-busy"); } }
  }
  async function members() {
    const ticket=++memberRevision;
    $("members-title").textContent=series.name+" · "+current;
    $("members").innerHTML=empty("读取成分…");
    $("dialog").showModal();
    try {
      const rows=await request("/members",{day:current,key:selected});
      if (ticket!==memberRevision) return;
      $("members").innerHTML='<table><thead><tr><th>按涨幅排序</th><th>涨跌幅</th><th>个股热度</th></tr></thead><tbody>'+
        rows.map(r=>`<tr><td>${demo?esc(r.name):'<a href="/stocks/'+encodeURIComponent(r.key)+'">'+esc(r.name)+' ↗</a>'}　${esc(r.key)}</td><td class="${tone(r.change)}">${pct(r.change)}</td><td>${fmt(r.score)}</td></tr>`).join("")+'</tbody></table>';
    } catch(e){if(ticket===memberRevision) $("members").textContent=e.message;}
  }
  $("date").onchange=()=>load($("date").value);
  $("day").onchange=()=>{selectDay($("day").value);chart?.select(current);};
  $("data").onclick=e=>{
    const b=e.target.closest("button");
    if (!b) return;
    const d=b.dataset;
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
  let timer;
  async function status(start=false) {
    clearTimeout(timer);
    $("refresh").disabled=true;
    try {
      const job=await request("/status");
      $("status").textContent=job.message;
      if(job.state==="running") {timer=setTimeout(()=>status(true),1800);return;}
      if(start&&job.state==="done") await load(job.day);
    } catch(e) {$("status").textContent=e.message;}
    $("refresh").disabled=false;
  }
  if(!demo) {
    $("refresh").onclick=async()=>{
      if (!confirm("确认联网读取东方财富当日收盘、板块、涨跌停池与人气榜？若主接口失败，将尝试腾讯沪深300行情和东方财富数据中心。仅在交易日 15 点后采集，已保存的日期不覆盖。")) return;
      $("refresh").disabled=true;
      $("status").textContent="正在提交…";
      try {
        await request("/refresh",{},{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({confirm:true})});
        await status(true);
      } catch(e) {
        $("status").textContent=e.message;
        $("refresh").disabled=false;
      }
    };
    status();
  }
  load();
})();
