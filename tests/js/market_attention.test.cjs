const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const source = readFileSync(path.join(__dirname, "../../src/ai_quant_assistant/web/static/market-heat.js"), "utf8");

function harness() {
  const elements = {};
  const byId = id => elements[id] ??= {value:"excess"};
  const context = vm.createContext({document:{getElementById:byId,querySelector:()=>({dataset:{demo:"1"}})}});
  vm.runInContext(source.split('  $("date").onchange')[0] + `
    globalThis.render = (a,rows) => {attentionRows=rows; renderAttention(a);};
    globalThis.member = row => memberTable([row],true);
    globalThis.opinion = renderOpinion;
  })();`,context);
  return {context, get:key=>byId("heat-"+key)};
}

test("attention shows accumulation and missing scores separately from actual zero", () => {
  const {context,get} = harness();
  context.render({parts:[{key:"tweet7d",name:"讨论",weight:35,value:0,reason:"已积累 3/20 次"}]},[]);
  assert.match(get("att-parts").innerHTML,/已积累 3\/20 次/);
  assert.match(get("att-parts").innerHTML,/<td>0<\/td><td>—/);
  assert.match(get("att-score").innerHTML,/—/);
  context.render({parts:[],weight:100,score:0,quadrant:"冰点"},[]);
  assert.match(get("att-score").innerHTML,/0.00/);
  assert.match(get("att-summary").textContent,/冰点/);
});

test("board ranking puts absent values last and escapes board and stock names", () => {
  const {context,get} = harness();
  const rows = [{key:"empty",name:"<b>缺失</b>",excess:null},{key:"zero",name:"零",excess:0}];
  context.render({note:"未记录"},rows);
  const html=get("att-boards").innerHTML;
  assert.ok(html.indexOf('data-att="zero"') < html.indexOf('data-att="empty"'));
  assert.match(html,/&lt;b&gt;缺失/);
  const member=context.member({name:"<img>",key:"600001",attention:{tweet7d:1234}});
  assert.match(member,/七日讨论/);
  assert.match(member,/1,234/);
  assert.doesNotMatch(member,/<img>/);
});

test("opinion distinguishes no votes from a missing source and escapes warnings", () => {
  const {context,get} = harness();
  context.opinion({vote:{status:"ready",total:0,up:0,down:0},forum:{error:"<b>未采集</b>"}});
  assert.match(get("vote").innerHTML,/暂无投票/);
  assert.doesNotMatch(get("vote").innerHTML,/50%|opinion-bar/);
  assert.match(get("forum").innerHTML,/&lt;b&gt;/);
  context.opinion({vote:{status:"ready",total:100,up:62,down:38,up_pct:62},
    forum:{count:1,target:2,posts:3,bullish:2,bearish:0,neutral:1,error:"HTTP 429"}});
  assert.match(get("vote").innerHTML,/62.00%/);
  assert.match(get("forum").innerHTML,/覆盖 1\/2 只/);
  assert.match(get("forum").innerHTML,/HTTP 429/);
});

test("independent updates do not overwrite the closing opinion or expose failed source markup", () => {
  const {context,get} = harness();
  context.opinion({vote:{status:"ready",total:100,up:62,down:38,up_pct:62}});
  const closing = get("vote").innerHTML;
  context.opinion({vote:{status:"ready",total:0,up:0,down:0},forum:{error:"<img>未采集"}}, "live-");
  assert.equal(get("vote").innerHTML, closing);
  assert.match(get("live-vote").innerHTML, /暂无投票/);
  assert.match(get("live-forum").innerHTML, /&lt;img&gt;/);
  assert.doesNotMatch(get("live-forum").innerHTML, /<img>/);
});
