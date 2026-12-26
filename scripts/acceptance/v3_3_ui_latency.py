import hashlib,json,math,sys
from pathlib import Path
from playwright.sync_api import sync_playwright
dist=Path("clients/windows-app/ui-next/dist").resolve()
out=Path("docs/v3/runs/ui-latency")
out.mkdir(parents=True, exist_ok=True)
res={"method":"Offline Edge. Capture Enter keydown (submit) or stop click, performance.now to first requestAnimationFrame with visible Chinese text. No driver, model, host or network. Nearest-rank percentiles. No warmup runs excluded."}
with sync_playwright() as pw:
    b=pw.chromium.launch(channel="msedge",headless=True)
    res["browser"]=b.version
    for kind, entry, event, label in [("enqueue","quick","keydown","正在发送"),("cancel","floating","click","正在停止")]:
        p=b.new_page(viewport={"width":480,"height":420})
        p.set_default_timeout(2400)
        p.context.set_offline(True)
        p.add_init_script("window.commands=[]; window.ipc={postMessage:x=>window.commands.push(JSON.parse(x))}")
        f=dist/f"{entry}.html"
        p.goto(f.as_uri())
        js="""([event,label])=>{
           window.ms=null;window.commands=[];
           addEventListener(event,function(e){
              const start=performance.now();
              function frame(){
                 if (document.body.innerText.includes(label)){window.ms=performance.now()-start;return}
                 if (performance.now()-start<1800) requestAnimationFrame(frame)
              }
              requestAnimationFrame(frame)
           },{once:true,capture:true})
        }"""
        samples=[];failed=[]
        for i in range(50):
            data=dict(language="zh-CN",session_generation=i+1,snapshot_seq=i+1,effective_mode="dry-run",
                      session={"phase":"waiting","verified":True},reduced_motion=True,
                      capabilities=dict(cancel=True,pause=True,revise=True,explicit_enqueue_v1=True,command_receipts_v1=True),
                      task=None if kind=="enqueue" else dict(id=f"A-{i}",revision=0,phase="running",title="整理销售记录"))
            try:
                p.evaluate("s=>window.__floating.state(s)",data)
                p.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r())))")
                if kind=="enqueue":
                    ctrl=p.get_by_test_id("command-textarea")
                    ctrl.fill("整理销售记录")
                else:
                    ctrl=p.get_by_test_id("task-stop")
                assert label not in p.locator("body").inner_text()
                p.evaluate(js,[event,label])
                if kind=="enqueue":ctrl.press("Enter")
                else:ctrl.click()
                p.wait_for_function("window.ms!==null")
                assert p.evaluate("kind=>commands.filter(c=>c.cmd===kind).length===1",kind)
                samples.append(round(p.evaluate("window.ms"),3))
                if i==0:p.screenshot(path=out/(kind+".png"))
            except Exception as exc:
                failed.append([i,type(exc).__name__])
                if len(failed)>3:break
        ss=sorted(samples)
        result=dict(samples=len(ss),failures=len(failed),errors=failed,sha256=hashlib.sha256(f.read_bytes()).hexdigest())
        if ss:
            result.update(p50_ms=ss[math.ceil(len(ss)*.5)-1],p95_ms=ss[math.ceil(len(ss)*.95)-1],max_ms=ss[-1],over_100ms=sum(x>100 for x in ss))
        print(kind,result)
        res[kind]=dict(result,values_ms=samples)
        p.close()
    b.close()
(out/"evidence.json").write_text(json.dumps(res,ensure_ascii=False,indent=2),encoding="utf8")