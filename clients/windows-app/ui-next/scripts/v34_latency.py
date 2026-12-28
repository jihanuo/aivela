"""L2 timing probe for shipped pages, running entirely offline in Edge."""
import argparse
import hashlib
import json
import math
from pathlib import Path

from playwright.sync_api import sync_playwright

DIST = Path(__file__).resolve().parents[1] / "dist"
BENCHMARK = """async (kind)=>{
  const frame = () => new Promise(r=>requestAnimationFrame(r))
  const input = document.querySelector('[data-testid="command-textarea"]')
  const text = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,"value").set
  const fill = (s) => {
    text.call(input,s)
    input.dispatchEvent(new InputEvent("input",{bubbles:true,data:s}))
  }
  const results = [], failures = []
  for (let i=0;i<100;i++) {
    const data={
      language:"zh-CN", session_generation:i+1, snapshot_seq:2*i+1,
      effective_mode:"dry-run", reduced_motion:true, mic_available:true, voice:{phase:"idle"},
      capabilities:{command_receipts_v1:true, explicit_enqueue_v1:true, bound_ptt_v1:true,
        write_hold_v1:true,cancel:true,revise:true},
      task:kind==="cancel" ? {id:"A-"+i,revision:0,title:"整理销售记录",phase:"running"} : null,
    }
    window.__floating.state(data)
    await frame()
    await frame()
    const label = ["input","enqueue","recording","cancel"].indexOf(kind)
    const expected = ["本月销售记录","正在发送","正在录音","正在停止"][label]
    if (kind==="enqueue"){ fill("整理销售记录"); await frame() }
    window.sent=[]
    const start = performance.now()
    if (kind==="input") fill(expected)
    else if (kind==="enqueue") input.dispatchEvent(new KeyboardEvent("keydown",{key:"Enter",bubbles:true}))
    else if (kind==="cancel") document.querySelector('[data-testid="task-stop"]').click()
    else window.__floating.state({...data,snapshot_seq:2*i+2,voice:{phase:"recording",utterance_id:"u"+i}})
    let visible = false
    do {
      await frame()
      visible = kind==="input" ? input.value===expected && input.getBoundingClientRect().height>0 :
        document.body.innerText.includes(expected)
    } while(!visible && performance.now()-start < 1600)
    const elapsed = performance.now()-start
    const writes = sent.filter(x=>["enqueue","cancel","revise","submit"].includes(x.cmd))
    if(!visible || (["cancel","enqueue"].includes(kind)
        ? (writes.length!==1 || writes[0].cmd!==kind) : writes.length!==0)) failures.push(i)
    else results.push(+elapsed.toFixed(3))
    if (failures.length>=3) break
  }
  return {values_ms:results,failed:failures}
}"""


def run(out: Path):
    out.mkdir(parents=True, exist_ok=True)
    record = {"method": "L2 synthetic DOM input/Enter/stop or mock recording snapshot to first rAF showing text. "
                        "No native host, microphone, model, driver or network. 100 samples each. "
                        "Nearest-rank percentiles, no warm-up samples removed."}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        record["browser"] = browser.version
        for kind in ("input","enqueue","recording","cancel"):
            page = browser.new_page(viewport={"width":480,"height":400})
            page.context.set_offline(True)
            page.add_init_script("window.sent=[];window.ipc={postMessage:s=>sent.push(JSON.parse(s))}")
            path = DIST / ("floating.html" if kind == "cancel" else "quick.html")
            page.goto(path.as_uri())
            if kind != "cancel":
                page.get_by_test_id("command-textarea").wait_for()
            metrics = page.evaluate(BENCHMARK,kind)
            values = sorted(metrics["values_ms"])
            stats = dict(samples=len(values), failures=len(metrics["failed"]), sha256=hashlib.sha256(path.read_bytes()).hexdigest())
            if values:
                stats.update(p50_ms=values[math.ceil(.5*len(values))-1],p95_ms=values[math.ceil(.95*len(values))-1],
                             max_ms=values[-1],over_100ms=sum(x>100 for x in values))
            record[kind] = stats | metrics
            print(kind,stats,flush=True)
            page.close()
        browser.close()
    (out / "evidence.json").write_text(json.dumps(record,indent=2),encoding="utf8")
    return int(any(record[k]["samples"] != 100 for k in ("input","enqueue","recording","cancel")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    raise SystemExit(run(parser.parse_args().out))
