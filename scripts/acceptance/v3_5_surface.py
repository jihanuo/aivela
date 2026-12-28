"""Local rendering checks, simulated host snapshots. No microphone or network."""
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "clients/windows-app"
OUT = ROOT / "build/v35"


def check(browser):
    page = browser.new_page(viewport={"width": 840, "height": 500}, device_scale_factor=1.5)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto((APP / "ui-next/dist/preview.html").as_uri())
    page.get_by_test_id("preview-lang").select_option("zh-CN")
    for theme in ["dark", "light"]:
        page.get_by_test_id("preview-theme").select_option(theme)
        for stage in ["running", "running-listening", "bargein", "paused"]:
            page.get_by_test_id("preview-state").select_option(stage)
            rail = page.get_by_test_id("task-capsule")
            rail.wait_for()
            page.wait_for_timeout(270)
            assert rail.evaluate("e => e.scrollWidth <= e.clientWidth && e.scrollHeight <= e.clientHeight")
            assert page.get_by_test_id("task-stop").is_visible()
            if stage == "running-listening":
                assert rail.get_by_test_id("voice-waveform").get_attribute("data-real-level") == "true"
            rail.screenshot(path=OUT / f"{theme}-{stage}.png", omit_background=True)
    page.goto((APP / "ui-next/dist/floating.html").as_uri())
    for mode in ("listening", "changing", "human", "review"):
        paused = mode in ("human", "review")
        phase = "paused" if paused else "running"
        task = dict(id="demo", title="Excel · 华南订单", revision=1, phase=phase, source="aivela")
        snapshot = dict(schema_version=1, generation=12, theme="dark", language="zh-CN",
                        session=dict(phase="waiting", verified=True), session_phase="waiting",
                        task=task, current_task="demo", run={**task, "steps":[]},
                        settings=dict(theme="dark", language="zh-CN"), mic_level=.68,
                        live=dict(on=mode=="changing", provider="demo", error=None),
                        capabilities=dict(pause=True, resume=True, cancel=True),
                        voice=dict(task_id="demo", revision=1, phase="idle" if paused else "recording",
                                   hold="in_flight" if mode=="review" else "blocked",
                                   pause_reasons=["user_takeover"] if paused else ["voice"]))
        page.evaluate("s => window.__floating.state(s)", snapshot)
        rail = page.get_by_test_id("task-capsule")
        rail.wait_for(timeout=3000)
        page.wait_for_timeout(220)
        assert rail.get_attribute("data-mode") == mode, rail.inner_text()
        if mode == "changing":
            assert rail.get_by_test_id("task-live").get_attribute("aria-pressed") == "true"
            assert rail.evaluate("e => e.scrollWidth <= e.clientWidth")
        rail.screenshot(path=OUT / f"task-{mode}.png", omit_background=True)
    page.goto((APP / "ui/overlay.html").as_uri())
    page.evaluate("""() => {
      document.body.style.background = '#f4f7fc'
      window.sendPointer = (seq, x, id = 'action-'+seq) => window.__overlay.upsert({
        annotation_id:id, seq, generation:1, rect:{x, y:80, w:150, h:44},
        style:id.startsWith('rt-preview-') ? 'info':'accent', kind:'pointer', ttl_ms:4000
      })
      sendPointer(1, 60)
    }""")
    page.wait_for_timeout(230)
    page.evaluate("sendPointer(2, 208)")
    page.wait_for_timeout(260)
    assert page.evaluate("__overlay.selfTest().annotations") == 1
    # WebView's canvas is in device pixels and screenshot clip in CSS pixels.
    assert page.evaluate("""() => {
        const a = annotations.get("action-2")
        return Math.abs(a.lastTip[0]*devicePixelRatio-283) < 1 &&
               Math.abs(a.lastTip[1]*devicePixelRatio-102) < 1
    }""")
    page.screenshot(path=OUT / "cursor.png", clip={"x": 108, "y": 24, "width": 164, "height": 90})
    page.evaluate("__overlay.interrupt(); sendPointer(2, 10)")
    assert page.evaluate("__overlay.selfTest().annotations") == 0
    page.evaluate("sendPointer(3, 208, 'rt-preview-1')")
    page.wait_for_timeout(230)
    page.screenshot(path=OUT / "preview.png", clip={"x": 108, "y": 24, "width": 164, "height": 90})
    assert page.evaluate("__overlay.selfTest().annotations") == 1
    assert page.evaluate("""() => {
        const start = annotations.get("rt-preview-1").startBorn
        sendPointer(4, 208, 'rt-preview-1')
        if (annotations.get("rt-preview-1").startBorn !== start) return false
        sendPointer(5, 338)
        return annotations.size === 1 && annotations.get("action-5").from !== null
    }""")
    page.emulate_media(reduced_motion="reduce")
    page.evaluate("sendPointer(6, 480)")
    page.wait_for_timeout(70)
    assert page.evaluate("Math.abs(annotations.get('action-6').lastTip[0]*devicePixelRatio-555)<1")
    page.evaluate("__overlay.setOrigin([-1920,0])")
    assert page.evaluate("__overlay.selfTest().annotations") == 0
    from v3_5_preview import build
    page.set_viewport_size({"width": 1024, "height": 840})
    page.goto(build().as_uri())
    page.locator("nav button").first.wait_for(timeout=4000)
    floating = page.frame_locator("#floating")
    for step in range(7):
        page.locator("nav button").nth(step).click()
        page.wait_for_timeout(280)
        if step < 6:
            assert floating.get_by_test_id("task-capsule").is_visible()
        if step == 4:
            assert floating.get_by_test_id("task-pause").is_disabled()
        if step == 2:
            page.locator("main").screenshot(path=OUT / "interaction.png")
        if step == 6:
            assert not floating.get_by_test_id("task-capsule").is_visible()
    page.locator("#next").click()
    floating.get_by_test_id("task-stop").click(timeout=3000)
    page.get_by_text("任务已停止", exact=True).wait_for(timeout=3000)
    assert not errors, errors


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        edge = p.chromium.launch(channel="msedge", headless=True)
        try:
            check(edge)
        finally:
            edge.close()
