"""Offline v3.3 IPC acceptance for the three actual single-file UI builds.

Uses separate Edge pages with mock host bridges, never the user's desktop,
real accounts, recordings or model services. Requires Playwright and Edge.
"""
import argparse
import hashlib
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

DIST = Path(__file__).resolve().parents[2] / "clients/windows-app/ui-next/dist"


def run(out: Path):
    out.mkdir(parents=True, exist_ok=True)
    checks = []
    errors = []
    requests = []

    def check(name, ok):
        checks.append({"name": name, "ok": bool(ok)})
        print("PASS" if ok else "FAIL", name)

    def snapshot(task="A", rev=1, **extra):
        return {
            "language": "zh-CN", "session_generation": 1,
            "session": {"verified": True, "phase": "waiting"},
            "settings": {"onboarded": True, "language": "zh-CN"},
            "effective_mode": "dry-run", "private_app": "EXCEL.EXE",
            "task": {"id": task, "revision": rev, "title": "整理本月销售记录 " + task,
                     "phase": "running", "source": "aivela", "verified_count": 2},
            "capabilities": {"pause": True, "revise": True, "cancel": True,
                             "queue_control_v1": True, "explicit_enqueue_v1": True, "command_receipts_v1": True},
            "mic_available": True, "reduced_motion": True, **extra,
        }

    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge", headless=True)
        context = b.new_context()
        context.set_offline(True)

        def page(name, width=480, height=305):
            p = context.new_page()
            p.set_default_timeout(20000)
            p.set_viewport_size({"width": width, "height": height})
            p.on("pageerror", lambda err: errors.append(str(err)[:100]))
            p.on("request", lambda r: requests.append(r.url.split(":")[0]) if r.url.startswith("http") else None)
            p.add_init_script("window.sent=[];window.ipc={postMessage:s=>window.sent.push(JSON.parse(s))}")
            p.goto((DIST / f"{name}.html").as_uri())
            return p

        seq = 0

        def project(p, data):
            nonlocal seq
            seq += 1
            p.evaluate("s=>(window.__ff || window.__floating).state(s)", {"snapshot_seq":seq, **data})
            p.wait_for_timeout(95)

        def writes(p):
            return p.evaluate("sent.filter(c=>['submit','revise','enqueue'].includes(c.cmd))")

        q = page("quick")
        f = page("floating", 510, 600)
        c = page("center", 940, 660)
        ta = q.get_by_test_id("command-textarea")
        project(q, snapshot())
        q.get_by_test_id("queue-toggle").click()
        project(q, snapshot("B", rev=0))
        project(f, snapshot("B", rev=0))
        check("T04 empty draft follows active task", q.get_by_test_id("steer-toggle").get_attribute("aria-pressed") == "true")
        f.get_by_test_id("task-capsule").locator("[aria-expanded]").click()
        f.get_by_test_id("task-details").get_by_text("修改…", exact=True).click()
        target = f.evaluate("sent.findLast(x=>x.cmd==='open_quick')")
        q.evaluate("t=>window.__floating.revise(t.task_id,t.revision)", target)
        ta.fill("保留已审核的行")
        ta.press("Enter")
        check("T04 details route B revision zero", len(writes(q)) == 1
              and (writes(q)[0]["cmd"], writes(q)[0]["task_id"], writes(q)[0]["revision"]) == ("revise", "B", 0))
        f.reload()
        q.reload()
        project(q, snapshot())
        ta.fill("只保留华东地区的数据，按日期从新到旧排序。")
        width = ta.bounding_box()["width"]
        check(f"T06 input usable width at 480 ({width}px)", width >= 320 and q.evaluate("innerWidth===480"))
        q.screenshot(path=out / "quick.png")
        q.get_by_test_id("command-progress").click()
        check("T13 progress keeps the draft", ta.input_value().startswith("只保留") and not writes(q))
        project(q, snapshot("B"))
        ta.press("Enter")
        check("T01 no retarget on task change", not writes(q) and ta.input_value().startswith("只保留"))
        q.screenshot(path=out / "changed-target.png")
        q.reload()
        project(q, snapshot())
        ta.fill("修改销售表")
        project(q, snapshot(rev=2))
        ta.press("Enter")
        check("T02 no retarget on revision change", not writes(q))
        q.reload()
        project(q, snapshot())
        ta.fill("只保留华东")
        ta.press("Enter")
        ta.press("Enter")
        check("T03 double Enter sends one bound revision", [x["cmd"] for x in writes(q)] == ["revise"])
        entry = writes(q)[0]
        check("T03 original context", entry["session_generation"] == 1 and entry["task_id"] == "A"
              and entry["revision"] == 1 and entry["mode"] == "dry-run" and entry["scope"] == "EXCEL.EXE")
        receipt = dict(command_id=entry["command_id"], intent="revise", task_id="A", revision=2, outcome="applying")
        snap = snapshot(rev=2, command_receipts=[receipt], manager_tab="tasks", navigation_seq=1)
        for p in (q,f,c):
            project(p, snap)
        check("T08 pending consistent across windows", ta.is_editable() is False
              and f.get_by_test_id("task-pause").is_disabled() and f.get_by_test_id("task-stop").is_enabled()
              and c.get_by_test_id("tasks-active-card").locator("button").first.is_disabled())
        check("T09 applying is not applied", "修改已应用" not in f.locator("body").inner_text())
        f.screenshot(path=out / "pending.png")
        snap["command_receipts"] = [dict(receipt, outcome="applied")]
        for p in (q,f,c):
            project(p,snap)
        check("T09 explicit admission", not ta.input_value() and "修改已应用" in f.locator("body").inner_text())
        q.get_by_test_id("queue-toggle").click()
        ta.fill("修改另一份合同")
        ta.press("Enter")
        check("T12 independent intent", writes(q)[-1]["cmd"] == "enqueue" and "task_id" not in writes(q)[-1])
        full = [dict(queue_id=f"q_{i:03d}", position=i, blocked=False) for i in range(1, 5)]
        rejected = dict(command_id=writes(q)[-1]["command_id"], intent="enqueue", outcome="rejected",
                        error="Task queue is full (4 tasks already queued).")
        project(q, dict(snap, queue=full, command_receipts=[rejected]))
        check("T14 full queue rejection preserves draft", ta.input_value()=="修改另一份合同" and ta.is_editable())
        queued = dict(snap, queue_paused=True, queue=[dict(queue_id="q_001", position=1, mode="dry-run",
                      target_app="EXCEL.EXE", blocked=False)])
        project(c, queued)
        c.screenshot(path=out / "queue.png")
        c.get_by_test_id("waiting-queue").locator("li button").click()
        check("T16 queue control addresses queue id", c.evaluate("sent.at(-1).cmd==='queue_remove' && sent.at(-1).queue_id==='q_001'"))
        history = snapshot("B", manager_tab="history", history_task_id="A", navigation_seq=2,
                           receipts=[dict(task_id="A",revision=2,title="任务 A",phase="done",summary="已核验 2 项"),
                                     dict(task_id="B",revision=1,title="任务 B",phase="failed",summary="目标丢失")])
        project(c, history)
        check("T25 exact receipt", "已核验 2 项" in c.get_by_test_id("history-detail").inner_text())
        c.screenshot(path=out / "receipt.png")
        project(c, dict(history,history_task_id="X",navigation_seq=3))
        check("T25 missing receipt", "找不到该任务的回执" in c.locator("body").inner_text()
              and "已核验 2 项" not in c.get_by_test_id("history-detail").inner_text())
        c.screenshot(path=out / "missing.png")
        redacted = dict(history, navigation_seq=4,
                        receipts=[dict(task_id="A", revision=2, title="[redacted]", phase="done", summary="")],
                        run=dict(id="A", revision=2, title="hidden title", result_summary="hidden summary"))
        project(c, redacted)
        detail = c.get_by_test_id("history-detail")
        check("T25 redacted receipt does not fall back to run fields", "[redacted]" in detail.inner_text()
              and "hidden" not in detail.inner_text() and detail.locator("button").first.is_disabled())
        project(f, snapshot(task="A",rev=2,notice={"kind":"result","text":"有一项待核验"},
                            run=None) | {"task":{"id":"A","revision":2,"phase":"completed","verified_count":1,"total":2}})
        check("T26 incomplete result", "待核验" in f.get_by_test_id("result-card").inner_text()
              and f.get_by_test_id("result-card").locator("button").count() == 2)
        f.screenshot(path=out / "partial.png")
        failed = dict(id="A", revision=2, phase="failed", title="整理销售记录" * 18)
        for kind, detail, action in [
            ("unknown", "写入结果暂时未知", "open_history"),
            ("target_lost", "目标窗口已关闭", "prefill_input"),
        ]:
            # Both repair paths are read-only until the user explicitly submits.
            project(f, snapshot(notice=dict(kind="error", code=kind, text=detail)) | {"task":failed})
            card = f.get_by_test_id("error-card")
            card.get_by_role("button", name="核对结果" if kind == "unknown" else "编辑后重试", exact=True).click()
            check("T26/T27 " + kind + " recovery is safe", not writes(f) and f.evaluate(
                "action=>sent.filter(c=>['open_history','prefill_input'].includes(c.cmd)).at(-1)?.cmd===action", action))
            f.screenshot(path=out / (kind + ".png"))
        check("no network or page errors", not requests and not errors)
        b.close()
    result = {"kind":"v3.3 offline Edge built UI, mock IPC", "checks":checks,
              "errors":errors, "network_requests":len(requests),
              "sha256":{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in DIST.glob("*.html")}}
    (out / "evidence.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return int(any(not item["ok"] for item in checks))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    raise SystemExit(run(parser.parse_args().out))
