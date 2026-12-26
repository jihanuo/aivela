"""Exercise built quick UI against Session.receive and real TaskControl TCP.
Playwright replaces Wry; no real model, Windows input, external network or user files.
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests/aivela")]
from test_v3_3_command_routing import stack
from aivela.integration.task_control import TaskControlClient


async def run(out):
    owner, model, controller, server, slot = stack()
    results = []

    def check(name, condition):
        if not condition:
            raise AssertionError(name)
        results.append(name)

    await server.start()
    try:
        client = TaskControlClient("127.0.0.1", server.port, server.token, owner.id)
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel="msedge", headless=True)
            page = await browser.new_page(viewport={"width":480, "height":360})
            await page.context.set_offline(True)
            await page.add_init_script("window.sent=[];window.ipc={postMessage:s=>window.sent.push(JSON.parse(s))}")
            page.set_default_timeout(12000)
            await page.goto((ROOT/"clients/windows-app/ui-next/dist/quick.html").as_uri())
            seq = 0

            async def project():
                nonlocal seq
                status = await client.status()
                seq += 1
                status.update(session_generation=1, snapshot_seq=seq, private_app=owner.target_app,
                              language="zh-CN", effective_mode=owner.mode,
                              session={"phase":"waiting","verified":True}, reduced_motion=True)
                if status["task"]:
                    status["task"]["source"] = "aivela"
                await page.evaluate("s=>window.__floating.state(s)", status)
                await page.wait_for_timeout(120)
                return status

            async def pop(kind):
                actions = await page.evaluate("""() => window.sent.splice(0).filter(
                    x=>['enqueue','submit','revise','cancel'].includes(x.cmd))""")
                check("one " + kind, len(actions)==1 and actions[0]["cmd"]==kind)
                action=actions[0]
                check(kind+" generation", action["session_generation"]==1)
                if kind=="enqueue":
                    check("bound scope", action["scope"]==owner.target_app and action["mode"]==owner.mode)
                    return await owner.send(action["command_id"], action["text"], replay=action.get("replay",False))
                data={k:action[k] for k in ("command_id","task_id","revision")}
                if kind=="revise":
                    data["instruction"]=action["instruction"]
                return await client._call("update" if kind=="revise" else kind,**data)

            await project()
            field=page.get_by_test_id("command-textarea")
            await field.fill("整理销售记录")
            await field.press("Enter")
            await pop("enqueue")
            snap=await project()
            check("first task started",snap["task"]["id"]=="t1" and len(model.prompts)==1)
            await field.fill("只保留华东地区")
            await page.get_by_test_id("command-progress").click()
            check("progress preserves draft",await field.input_value()=="只保留华东地区")
            await field.press("Enter")
            await field.press("Enter")
            model.steer_result={"applied":False,"status":"queued"}
            await pop("revise")
            snap=await project()
            check("pending revision retained",snap["command_receipts"][-1]["outcome"]=="applying"
                  and len(model.steers)==1 and not await field.is_editable())
            await controller.confirm_plan("t1",True)
            snap=await project()
            check("actual admission clears draft",snap["command_receipts"][-1]["outcome"]=="applied"
                  and not await field.input_value())
            await page.get_by_test_id("queue-toggle").click()
            await field.fill("修改另一份合同")
            await field.press("Enter")
            await pop("enqueue")
            snap=await project()
            check("explicit intent preserved",len(snap["queue"])==1 and len(model.steers)==1 and len(model.prompts)==1)
            await page.get_by_test_id("command-stop").click()
            await pop("cancel")
            snap=await project()
            check("queue suspended",snap["queue_paused"] and len(model.prompts)==1)
            await client._call("queue_resume",command_id="user-resume")
            snap=await project()
            check("manual resume starts correct task",snap["task"]["id"]=="t2" and len(model.prompts)==2
                  and "修改另一份合同" in model.prompts[-1] and not snap["queue"])
            await owner.stop()
            check("queue cleared",not (await client.status())["queue"])
            await browser.close()
    finally:
        await server.stop()
    evidence={"checks":results,"host":"Playwright IPC adapter (not Wry)",
              "runtime":"production session router and TaskControl TCP","model":"in-memory fake"}
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(len(results),"passed")


if __name__=="__main__":
    args=argparse.ArgumentParser()
    args.add_argument("--output",type=Path,required=True)
    asyncio.run(run(args.parse_args().output))
