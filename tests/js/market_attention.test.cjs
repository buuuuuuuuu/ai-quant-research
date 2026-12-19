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
