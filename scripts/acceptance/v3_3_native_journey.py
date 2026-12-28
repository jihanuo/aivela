"""Real production Wry executable, owned Python brain, private profiles, no live writes.

Set AIVELA_APP to the unpacked Aivela.exe. Only the offline demo receives
a prompt. The OpenCode run attaches an isolated package child, waits for a verified control channel and declines disclosure.
"""

import asyncio
import hashlib
import json
import tempfile
import time
from pathlib import Path

import v3_1_ui_host_smoke as host
from v3_1_ui_host_smoke import base


async def run_one(root, backend, evidence):
    cfg = {
        "backend": backend,
        "desktop_state": True,
        "task_control": True,
        "opencode_bin": str(host.APP.parent / "resources/opencode.exe"),
    }
    if backend == "opencode":
        # Only DeepSeek has a verified OpenCode config. Do not send a prompt.
        cfg.update(provider="deepseek", model="deepseek-flash")
    session = host.HostSession(root, settings_extra=cfg)
    before = time.monotonic()
    if backend == "opencode":
        import v3_3_bundled_runtime as runtime

        proc, port, token = runtime.spawn(host.APP.parent, root)
        url = f"ws://127.0.0.1:{port}/v1/session"
        session.env_extra.update(FREEFALL_BRAIN_URL=url, FREEFALL_OWNER_BRAIN=url, FREEFALL_OWNER_TOKEN=token)
        try:
            await asyncio.wait_for(runtime.listen(proc, port), 35)
        except BaseException:
            await runtime.stop(proc)
            raise
    try:
        await session.launch(bundled_brain=True)
    except BaseException:
        if backend == "opencode":
            await runtime.stop(proc)
        raise
    try:
        center = session.mgr
        assert await base.wait_js(center, "typeof window.__ff?.state==='function'", 8)
        # Observe the host snapshots without faking a command or response.
        # Only retain status counters, no credentials, titles or screen contents.
        await base.eval_js(
            center,
            """(() => {
          const original=window.__ff.state;
          window.audit=[];
          window.__ff.state=function(s){
            const row={brain:s.brain?.state, verified:s.session?.verified, phase:s.session?.phase,
              generation:s.session_generation, explicit:!!s.capabilities?.explicit_enqueue_v1,
              done:JSON.stringify([s.run,s.entries,s.session?.detail,s.say,s.transcripts,s.tasks]).includes("dry run finished"),
              consent:!!s.consent, steps:s.steps?.length, tasks:s.tasks?.length};
            if(JSON.stringify(row)!==JSON.stringify(window.audit.at(-1)))window.audit.push(row);
            return original.call(this,s)
          };
          window.ipc.postMessage(JSON.stringify({cmd:'save_settings',reduced_motion:true}));return true;
        })()""",
        )
        assert await base.wait_js(center, "audit.some(s=>s.brain==='ready')", 37), "brain unavailable"
        assert not await base.eval_js(center, "audit.some(s=>s.verified)"), "premature verification"
        evidence["ready_ms"] = round(1000 * (time.monotonic() - before))
        await base.eval_js(center, "window.ipc.postMessage(JSON.stringify({cmd:'open_quick'})); true")
        quick = await base.connect_target(session.cdp_port, "Aivela Floating Quick", 40, 0.2)
        assert quick
        field = "document.querySelector('[data-testid=command-textarea]')"
        assert await base.wait_js(quick, "!!" + field)
        await base.eval_js(quick, field + ".focus();true")
        await host.type_text(quick, "Preview a sample note")
        assert await base.wait_js(quick, field + ".value==='Preview a sample note'")
        await host.press_key(quick, "Enter", "Enter", 13)
        assert await base.wait_js(center, "audit.some(s=>s.verified)", 12), "no verified session"
        if backend == "opencode":
            assert await base.wait_js(center, "audit.some(s=>s.consent)", 10), "no consent dialog"
            assert await base.wait_js(center, "audit.some(s=>s.generation>0 && s.explicit)", 42), "no runtime control"
            assert await base.eval_js(
                center,
                """(() => {
              const btn=Array.from(document.querySelectorAll('button')).find(b=>b.textContent.trim()==='Decline');
              if(!btn)return false;btn.click();return true;
            })()""",
            )
            assert await base.wait_js(center, "audit.at(-1).consent===false && !audit.at(-1).tasks", 8)
            evidence["declined"] = True
        else:
            assert await base.wait_js(center, "audit.some(s=>s.done)", 25), "demo terminal result missing"
        evidence["success"] = True
    finally:
        try:
            evidence["trace"] = await base.eval_js(session.mgr, "window.audit")
        finally:
            try:
                evidence["shutdown"] = await session.close()
            finally:
                if backend == "opencode":
                    evidence["child_exit"] = await runtime.stop(proc)
        assert evidence["shutdown"]["exit_code"] == 0


async def main():
    assert host.APP.is_file() and (host.APP.parent / "brain/python/python.exe").is_file()
    data = {"exe_sha256": hashlib.sha256(host.APP.read_bytes()).hexdigest()}
    for backend in ("native", "opencode"):
        data[backend] = target = {}
        with tempfile.TemporaryDirectory(prefix="aivela-e2e-", ignore_cleanup_errors=True) as temp:
            try:
                await run_one(Path(temp), backend, target)
            except Exception as exc:
                target["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            (host.OUT_DIR / "bundled.json").write_text(json.dumps(data, indent=2), encoding="utf8")
            print(backend, target.get("error", "ok"), flush=True)
    return int(any("error" in data[k] for k in ("native", "opencode")))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
