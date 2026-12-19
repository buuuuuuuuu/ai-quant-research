const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const source = readFileSync(path.join(__dirname, "../../src/ai_quant_assistant/web/static/sentiment-study.js"), "utf8");

function setup() {
  const nodes = new Map();
  function get(id) {
    if (!nodes.has(id)) nodes.set(id, {value: "", dataset: {demo: "0"}});
    return nodes.get(id);
  }
  get("dimension").value = "money";
  get("study-form").elements = {horizon: {value: "5"}};
  const calls = [];
  function fetch(url, options) {
    return new Promise(resolve => calls.push({
      url, signal: options.signal, reply: data => resolve({ok: true, json: async () => data})
    }));
  }
  vm.runInNewContext(source, {
    document: {getElementById: get, querySelector: get}, fetch, URLSearchParams, AbortController
  });
  return {get, calls, form: get("study-form")};
}

const coverage = {minimum: 60, snapshots: 62, scored: 61, verified: 60, status: "ready", cutoff: "2026-12-01"};
const flush = () => new Promise(resolve => setImmediate(resolve));

test("only an explicit analysis requests outcomes, changing the horizon hides old results", async () => {
  const {get, calls, form} = setup();
  assert.equal(calls.length, 1);
  assert.doesNotMatch(calls[0].url, /horizon/);
  calls[0].reply(coverage);
  await flush();
  assert.equal(get("analyze").disabled, false);
  get("report").hidden = false;
  form.onchange({target: {name: "horizon"}});
  assert.equal(calls.length, 1);
  assert.equal(get("report").hidden, true);
  form.onsubmit({preventDefault() {}});
  assert.match(calls[1].url, /as_of=2026-12-01&horizon=5/);
});

test("a late response cannot unlock a different dimension below the threshold", async () => {
  const {get, calls, form} = setup();
  get("dimension").value = "quadrant";
  form.onchange({target: get("dimension")});
  assert.equal(calls[0].signal.aborted, true);
  assert.match(calls[1].url, /dimension=quadrant/);
  calls[1].reply({...coverage, status: "collecting", scored: 59, verified: 59});
  await flush();
  calls[0].reply(coverage);
  await flush();
  assert.equal(get("analyze").disabled, true);
  assert.equal(get("report").hidden, true);
  assert.match(get("guide-title").textContent, /还需 1 份/);
});

test("topic studies display their own evidence, with no automatic analysis or live samples", async () => {
  const {get, calls, form} = setup();
  for (const dimension of ["experience", "emotion", "family", "money"]) {
    get("dimension").value = dimension;
    form.onchange({target:get("dimension")});
    const call = calls.at(-1);
    assert.ok(call.url.includes("dimension=" + dimension));
    assert.doesNotMatch(call.url, /horizon=/);
    call.reply({...coverage, dimension, status:"collecting", scored:1, verified:1});
    await flush();
    assert.equal(get("analyze").disabled, true);
    assert.equal(get("topic-note").hidden, dimension === "money");
    if (dimension !== "money") assert.match(get("guide-note").textContent, /股吧抽样/);
    assert.equal(get("first-field").textContent, {
      experience:"小白变化（分）", emotion:"狂热变化（分）", family:"话题分", money:"赚钱效应"
    }[dimension]);
  }
});
