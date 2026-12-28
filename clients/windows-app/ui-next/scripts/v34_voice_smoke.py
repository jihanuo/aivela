"""L2 offline acceptance with the shipped pages and a synthetic WebView bridge."""
from pathlib import Path
import argparse
import hashlib
import json

from playwright.sync_api import sync_playwright


DIST = Path(__file__).resolve().parents[1] / "dist"


def run(out: Path):
    out.mkdir(parents=True, exist_ok=True)
    checks, errors, traffic = [], [], []
    seq = 0

    def check(name, ok):
        checks.append({"name": name, "passed": bool(ok)})
        print("PASS" if ok else "FAIL", name)

    def snapshot(page, **changes):
        nonlocal seq
        seq += 1
        data = dict(language="zh-CN", session_generation=3, snapshot_seq=seq,
                    settings=dict(onboarded=True, language="zh-CN"),
                    effective_mode="dry-run", reduced_motion=True, mic_available=True,
                    task=dict(id="A", title="整理本月华东地区的全部月报，核对已付款项", revision=0, phase="running"),
                    voice=dict(phase="idle", devices=[]),
                    capabilities=dict(bound_ptt_v1=True, write_hold_v1=True, pause=True, cancel=True,
                                      command_receipts_v1=True, explicit_enqueue_v1=True, revise=True))
        page.evaluate("s=>(window.__ff||window.__floating).state(s)", data | changes)
        page.wait_for_timeout(130)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        context = browser.new_context()
        context.set_offline(True)

        def page(name, width=480, height=420):
            p = context.new_page()
            p.set_default_timeout(8000)
            p.set_viewport_size(dict(width=width, height=height))
            p.on("pageerror", lambda exc: errors.append(str(exc)[:90]))
            p.on("request", lambda req: traffic.append(req.resource_type) if req.url.startswith("http") else None)
            p.add_init_script("window.sent=[];window.ipc={postMessage:x=>sent.push(JSON.parse(x))}")
            p.goto((DIST / f"{name}.html").as_uri())
            return p

        q = page("quick")
        f = page("floating")
        c = page("center", 960, 690)
        snapshot(q)
        field = q.get_by_test_id("command-textarea")
        field.fill("核对金额")
        field.evaluate("el=>el.setSelectionRange(1,3)")
        q.get_by_test_id("command-progress").click()
        check("progress preserves focus and selection", field.evaluate(
            "el=>el===document.activeElement && el.selectionStart===1 && el.selectionEnd===3"))
        check("input at 480 CSS px >=420", field.bounding_box()["width"] >= 420)
        mic = q.get_by_test_id("mic-button")
        mic.focus()
        q.keyboard.down("Space")
        check("PTT includes original task and draft guard", q.evaluate("""()=>{
          const x=sent.filter(c=>c.cmd==='ptt_start')
          return x.length===1 && x[0].intent==='revise' && x[0].task_id==='A' && x[0].revision===0 &&
                 x[0].draft===true && x[0].session_generation===3 && x[0].surface==='quick'
        }"""))
        turn = dict(utterance_id="u1", task_id="A", revision=0, intent="revise", phase="recording",
                    hold="pending", app_label="Excel", anchor_label="月报 · 华东 · C2:C17")
        for p in (q, f, c):
            snapshot(p, voice=turn, manager_tab="tasks", navigation_seq=1)
        check("unconfirmed hold stays pending across all surfaces", all(
            "正在暂停下一步" in p.locator("body").inner_text() for p in (q, f, c)))
        for p in (q, f, c):
            snapshot(p, voice=turn | dict(hold="blocked", partial="只算已付款的"),
                     manager_tab="tasks", navigation_seq=1)
        check("acknowledged hold across all surfaces", all(
            "在听，下一步已暂停" in p.locator("body").inner_text() for p in (q, f, c)))
        q.screenshot(path=out/"quick-ptt.png")
        f.screenshot(path=out/"capsule.png")
        q.keyboard.up("Space")
        check("normal release once", q.evaluate("sent.filter(s=>s.cmd==='ptt_stop').length===1"))
        final = dict(turn, phase="draft", hold="blocked", final="只算已付款的")
        snapshot(q, voice=final)
        q.screenshot(path=out/"draft.png")
        q.get_by_text("追加到草稿").click()
        snapshot(q, voice=final)
        check("draft merged once, duplicate final stays dismissed",
              field.input_value()=="核对金额\n只算已付款的" and not q.get_by_test_id("voice-review").count())
        check("no autonomous command", q.evaluate(
            "!sent.some(s=>['enqueue','submit','revise','confirm'].includes(s.cmd))"))
        snapshot(q, theme="dark")
        q.set_viewport_size(dict(width=355, height=440))
        field.fill("第一行\n第二行\n第三行\n第四行\n第五行")
        # Allow Chromium to finish the resize before sampling the new viewport.
        q.wait_for_function("()=>document.documentElement.scrollWidth<=innerWidth", timeout=1500)
        layout = field.evaluate("""el=>({h:el.getBoundingClientRect().height, cssHeight:getComputedStyle(el).height,
            scrollH:el.scrollHeight,clientH:el.clientHeight,w:document.documentElement.scrollWidth,viewport:innerWidth})""")
        check("3-line cap and narrow layout", field.bounding_box()["height"] <= 72 and
              field.evaluate("el=>el.scrollHeight>el.clientHeight") and
              q.get_by_test_id("command-stop").is_visible() and
              q.evaluate("document.documentElement.scrollWidth<=innerWidth"))
        q.screenshot(path=out/"narrow.png")
        snapshot(c, task=None, settings=dict(onboarded=False,language="zh-CN"))
        c.get_by_text("演练任务操作").click()
        c.get_by_role("button",name="C2:C17",exact=True).press("Enter")
        c.get_by_text("填入示例转写").press("Enter")
        c.get_by_text("应用修改").press("Enter")
        c.get_by_label("C7").fill("7000")
        panel=c.get_by_test_id("onboarding-practice")
        panel.screenshot(path=out/"takeover.png")
        check("sample pauses after direct edit", c.get_by_test_id("practice-total").inner_text()=="12,000")
        c.get_by_text("继续",exact=True).press("Enter")
        check("manual resume recomputes sample", c.get_by_test_id("practice-total").inner_text()=="13,000")
        panel.screenshot(path=out/"practice-end.png")
        c.get_by_text("重置",exact=True).press("Enter")
        c.get_by_text("退出练习",exact=True).press("Enter")
        check("practice exits without authorizing or touching services", c.evaluate(
            "!sent.some(s=>['submit','revise','enqueue','ptt_start','save_settings','consent_accept'].includes(s.cmd))"))
        snapshot(c, task=None, voice=dict(phase="idle", devices=[dict(id="d1",label="本地测试设备")]))
        c.get_by_text("语音",exact=True).first.click()
        c.get_by_text("测试输入 · 5 秒").click()
        c.get_by_text("取消录音",exact=True).click()
        check("device test and cancellation isolated", c.evaluate(
            "JSON.stringify(sent.filter(s=>s.cmd==='voice_test').map(s=>s.enabled))==='[true,false]'"))
        c.screenshot(path=out/"voice.png")
        check("no page errors or network activity", not errors and not traffic)
        browser.close()
    result = dict(kind="L2 offline Edge, simulated native host and microphone",checks=checks,errors=errors,
                  narrow_layout=layout,
                  external_requests=len(traffic),sha256={p.name:hashlib.sha256(p.read_bytes()).hexdigest()
                                                       for p in DIST.glob("*.html")})
    (out / "evidence.json").write_text(json.dumps(result, ensure_ascii=False, indent=2),encoding="utf8")
    return int(any(not row["passed"] for row in checks))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    raise SystemExit(run(parser.parse_args().out))
