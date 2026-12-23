"""Browser contract for the local chart, date linking, and missing observations."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app

CHROME = shutil.which("google-chrome") or shutil.which("chromium")
STATIC = Path(__file__).resolve().parents[1] / "src/ai_quant_assistant/web/static"


@pytest.mark.skipif(not CHROME, reason="Chromium browser unavailable")
def test_topic_comparisons_and_selection(tmp_path):
    with TestClient(create_app(_settings(tmp_path))) as client:
        html = client.get("/market/heat/behavior?demo=true").text
        data = client.get("/api/v1/market-heat/behavior?demo=true").json()
    data["rows"][-2]["topics"] = {"reason": "该快照未记录话题计数，无法补算"}
    fixture = json.dumps(data, ensure_ascii=False).replace("<", r"\u003c")
    setup = """<script>
    window.calls=[];
    window.fetch=async(url,opts)=>{
      window.calls.push([url,opts?.method]);
      return Response.json(PAYLOAD);
    };
    </script>""".replace("PAYLOAD", fixture)
    html = html.replace('"/assets/', f'"{STATIC.as_uri()}/').replace("</head>", setup + "</head>")
    (tmp_path / "topics.html").write_text(html, encoding="utf-8")
    harness = """<!doctype html><meta charset="utf-8"><output id="result">pending</output>
<script>
async function test(width) {
  const frame=document.createElement("iframe");
  frame.width=width; frame.height=950; frame.src="topics.html";
  const loaded=new Promise(resolve=>frame.onload=resolve);
  document.body.append(frame);
  await loaded;
  const doc=frame.contentDocument, win=frame.contentWindow;
  const get=id=>doc.getElementById(id);
  const check=(ok,msg)=>{if(!ok)throw Error(width+" "+msg);};
  for(let i=0;i<25 && !doc.querySelector("#topic-chart canvas");i++)
    await new Promise(resolve=>setTimeout(resolve,20));
  check(doc.querySelector("#topic-chart canvas"),"missing chart");
  const pressed=()=>doc.querySelectorAll("#topic-cards [aria-pressed=true]").length;
  check(pressed()===2,"pair default");
  doc.querySelector('#comparisons [data-show=all]').click();
  check(pressed()===5,"all indicators");
  doc.querySelector('[data-topic=family]').click();
  check(pressed()===4,"custom selection");
  doc.querySelector('#market-period [data-days="7"]').click();
  check(get("market-day").length===7,"window");
  const move=key=>doc.querySelector("#topic-chart .workbench-time-plot").dispatchEvent(
    new win.KeyboardEvent("keydown",{key,bubbles:true}));
  move("ArrowLeft");
  check(get("market-day").selectedIndex===1,"previous date");
  check(get("topic-state").textContent.includes("无法补算"),"missing count notice");
  check(doc.querySelector("[data-topic=novice] strong").textContent==="—","missing is not zero");
  check(get("market-chart-readout").textContent.includes(get("market-day").value),"linked selection");
  move("Escape");
  check(get("market-day").selectedIndex===0,"reset");
  check(doc.querySelector("#signal-experience a").href.includes("dimension=experience&demo=true"),"study link");
  check(doc.documentElement.scrollWidth<=width,"overflow");
  check(win.calls.every(([url,method])=>!method && !url.includes("investor-sources")),"unexpected write or collection");
  frame.remove();
}
(async()=>{
  try {
    for (const width of [390,768,1440]) await test(width);
    document.getElementById("result").textContent="passed";
  } catch(e){document.getElementById("result").textContent=String(e);}
})();
</script>"""
    path = tmp_path / "test.html"
    path.write_text(harness, encoding="utf-8")
    output = subprocess.run(
        [
            CHROME,
            "--headless",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--allow-file-access-from-files",
            "--virtual-time-budget=8000",
            f"--user-data-dir={tmp_path / 'profile'}",
            "--dump-dom",
            path.as_uri(),
        ],
        capture_output=True,
        text=True,
        timeout=45,
        check=True,
    )
    assert '<output id="result">passed</output>' in output.stdout, output.stdout[:1200]
