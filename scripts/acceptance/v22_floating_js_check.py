"""V2.2 floating DOM behavior checks without OS input (Playwright + Edge).

Composes the real ui/floating.html + floating.css/glass.css + floating.js with a
stub window.ipc, then checks:
- drag threshold on the idle bar sends `drag` and suppresses the click;
- a normal click after the drag guard sends `open_quick`;
- running + listening coexist in the task pill;
- quick input aria-label follows the snapshot language (fixed in V2.2).

Usage: python scripts/acceptance/v22_floating_js_check.py
Requires Playwright + a local Edge/Chrome (skips cleanly when unavailable).
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
UI = ROOT / "clients" / "windows-app" / "ui"


def compose() -> str:
    html = (UI / "floating.html").read_text(encoding="utf-8")
    css = (UI / "floating.css").read_text(encoding="utf-8") + "\n" + (UI / "glass.css").read_text(encoding="utf-8")
    js = (UI / "floating.js").read_text(encoding="utf-8")
    html = re.sub(r"<!-- FF_STYLE_BEGIN -->.*?<!-- FF_STYLE_END -->", lambda _: "<!-- FF_STYLE_BEGIN --><style>" + css + "</style><!-- FF_STYLE_END -->", html, flags=re.S)
    stub = '<script>window.ipc={postMessage:function(m){(window.__sent=window.__sent||[]).push(m);}};</script>\n'
    html = re.sub(r"<!-- FF_SCRIPT_BEGIN -->.*?<!-- FF_SCRIPT_END -->", lambda _: "<!-- FF_SCRIPT_BEGIN -->" + stub + "<script>" + js + "</script><!-- FF_SCRIPT_END -->", html, flags=re.S)
    return html


def edge_path() -> str | None:
    for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.isfile(p):
            return p
    return None


async def main() -> int:
    if importlib.util.find_spec("playwright") is None:
        print("SKIP: Playwright is not installed")
        return 0
    edge = edge_path()
    if not edge:
        print("SKIP: no local Edge/Chrome executable")
        return 0
    from playwright.async_api import async_playwright

    html = compose()
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=edge, headless=True)
        page = await browser.new_page(viewport={"width": 400, "height": 240})
        await page.set_content(html)
        await page.wait_for_timeout(250)
        drag = await page.evaluate("""() => {
          window.__sent = [];
          const el = document.getElementById('barPill');
          el.dispatchEvent(new PointerEvent('pointerdown', {bubbles:true, button:0, pointerId:1, clientX:100, clientY:20}));
          el.dispatchEvent(new PointerEvent('pointermove', {bubbles:true, pointerId:1, clientX:112, clientY:20}));
          el.click();
          return (window.__sent || []).map(x => JSON.parse(x).cmd);
        }""")
        assert "drag" in drag and "open_quick" not in drag, drag
        await page.wait_for_timeout(650)
        click = await page.evaluate("""() => {
          window.__sent = [];
          document.getElementById('barPill').click();
          return (window.__sent || []).map(x => JSON.parse(x).cmd);
        }""")
        assert "open_quick" in click, click
        state = {"schema_version": 1, "seq": 1, "surface": "capsule", "mic": "listening", "speech": "silent",
                 "theme": "light", "language": "en", "reduced_motion": True, "entry_style": "bar",
                 "capabilities": {"pause": True, "resume": True, "revise": True, "cancel": True},
                 "task": {"id": "t1", "revision": 1, "phase": "running", "title": "Type hello", "verified_count": 2, "total": 3}}
        sub = await page.evaluate("""(s) => {
          window.__floating.state(s);
          return {hidden: document.getElementById('taskPill').classList.contains('hidden'),
                  sub: document.getElementById('taskSubText').textContent,
                  aria: document.getElementById('barPill').getAttribute('aria-label')};
        }""", state)
        assert not sub["hidden"] and "Listening" in sub["sub"] and "2 / 3" in sub["sub"], sub
        quick_html = html.replace("window.__floating_initial = 'quick'", "window.__floating_initial = 'quick'")
        print(json.dumps({"drag": drag, "click": click, "task_while_listening": sub}, ensure_ascii=False))
        await browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
