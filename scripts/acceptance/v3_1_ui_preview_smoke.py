#!/usr/bin/env python3
"""V3.1 Aivie UI preview + overlay + trusted-confirm visual/automated smoke.

Drives the built deterministic preview (ui-next/dist/preview.html) in headless
Edge/Playwright with an in-memory mock bridge: no real microphone, desktop,
model API or network request is made. Covers every fixture state in light and
dark themes, keyboard/IME/mock interaction, token WCAG contrast, overlay canvas
annotations (click-through + TTL cleanup), and the solid Aivie confirm card.
"""
from __future__ import annotations

import asyncio
import datetime
import os
import hashlib
import json
import math
import pathlib
import re
import sys

try:
    from playwright.async_api import async_playwright
except Exception as exc:  # pragma: no cover
    print(f"missing playwright: {exc}")
    sys.exit(2)

ROOT = pathlib.Path(__file__).resolve().parents[2]
PREVIEW = ROOT / "clients" / "windows-app" / "ui-next" / "dist" / "preview.html"
OVERLAY = ROOT / "clients" / "windows-app" / "ui" / "overlay.html"
CONFIRM = ROOT / "clients" / "windows-app" / "ui" / "confirm.html"
PUPPERTINO = ROOT / "clients" / "windows-app" / "ui" / "vendor" / "puppertino" / "puppertino-desktop.scoped.css"
CONFIRM_APPLE = ROOT / "clients" / "windows-app" / "ui" / "confirm-apple.css"
OUT = pathlib.Path(os.environ.get("AIVELA_UI_SMOKE_DIR") or ROOT / "docs" / "v3" / "runs" / "v3.3-ui") / "preview"
OUT.mkdir(parents=True, exist_ok=True)

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]
EDGE = next((p for p in EDGE_CANDIDATES if pathlib.Path(p).is_file()), None)

checks: list[dict] = []
screenshots: list[str] = []


def check(name: str, ok: bool, details=None, required: bool = True) -> None:
    checks.append({"name": name, "ok": bool(ok), "required": required, "details": details if details is not None else {}})
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}")


# ---------------------------------------------------------------------------
# Contrast helpers
# ---------------------------------------------------------------------------
def parse_color(raw: str):
    s = str(raw or "").strip()
    m = re.match(r"#([0-9a-fA-F]{3,8})$", s)
    if m:
        h = m.group(1)
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h[:3])
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    m = re.match(r"rgba?\(([^)]+)\)", s)
    if m:
        parts = [p.strip() for p in m.group(1).replace("/", " ").replace(",", " ").split()]
        if len(parts) >= 3:
            return tuple(int(float(x)) for x in parts[:3])
    return None


def luminance(rgb):
    def f(c):
        c = c / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(rgb[0]) + 0.7152 * f(rgb[1]) + 0.0722 * f(rgb[2])


def contrast(a, b) -> float:
    la, lb = luminance(a), luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def composite_over(rgba_str: str, bg=(0, 0, 0)):
    s = str(rgba_str or "")
    m = re.match(r"rgba\(([^)]+)\)", s)
    if not m:
        c = parse_color(s)
        return c or bg
    parts = [float(p.strip()) for p in m.group(1).replace("/", " ").replace(",", " ").split()]
    if len(parts) < 4:
        return (int(parts[0]), int(parts[1]), int(parts[2]))
    a = parts[3]
    if a > 1:
        a /= 255.0
    return tuple(round(a * parts[i] + (1 - a) * bg[i]) for i in range(3))


PROBE_JS = """() => {
  const q = (s) => document.querySelector(s);
  const ta = q('[data-testid=command-textarea]');
  const rect = (s) => { const e = q(s); return e ? e.getBoundingClientRect().toJSON() : null; };
  return {
    surface: (q('[data-testid=preview-surface]') || {}).value || '',
    state: (q('[data-testid=preview-state]') || {}).value || '',
    floating: !!q('[data-testid=floating-stage]'),
    anchor: !!q('[data-testid=idle-anchor]'),
    bar: !!q('[data-testid=idle-bar]'),
    voice: !!q('[data-testid=voice-capsule]'),
    task: !!q('[data-testid=task-capsule]'),
    details: !!q('[data-testid=task-details]'),
    result: !!q('[data-testid=result-card]'),
    error: !!q('[data-testid=error-card]'),
    subFinal: (q('[data-testid=subtitle-final]') || {}).textContent || '',
    subPartial: (q('[data-testid=subtitle-partial]') || {}).textContent || '',
    taskText: (q('[data-testid=task-capsule]') || {}).innerText || '',
    detailsText: (q('[data-testid=task-details]') || {}).innerText || '',
    resultText: (q('[data-testid=result-card]') || {}).innerText || '',
    errorText: (q('[data-testid=error-card]') || {}).innerText || '',
    commandBar: !!q('[data-testid=command-bar]'),
    taValue: ta ? ta.value : '',
    taDisabled: ta ? ta.disabled : null,
    taHeight: ta ? Math.round(ta.getBoundingClientRect().height) : null,
    sendDisabled: q('[data-testid=send-button]') ? q('[data-testid=send-button]').disabled : null,
    scopePanel: !!q('[data-testid=scope-panel]'),
    center: !!q('[data-testid=center-app]'),
    onboarding: !!q('[data-testid=onboarding]'),
    heading: (q('[data-testid=center-page] h1') || {}).textContent || '',
    reduce: document.documentElement.dataset.reducedMotion || '',
    material: document.documentElement.dataset.material || '',
    dark: document.documentElement.classList.contains('dark'),
    scrollW: document.documentElement.scrollWidth,
    innerW: window.innerWidth,
    zoom: (q('[data-testid=preview-canvas]') || {}).style ? q('[data-testid=preview-canvas]').style.zoom : '',
    canvasText: (q('[data-testid=preview-stage]') || {}).innerText && q('[data-testid=preview-stage]').innerText.slice(0, 800),
    floatWrap: rect('[data-testid=preview-floating-wrap]'),
    quickWrap: rect('[data-testid=preview-quick-wrap]'),
    centerWin: rect('[data-testid=preview-center-window]'),
    pausedLabel: q('[data-testid=task-pause]') ? q('[data-testid=task-pause]').getAttribute('aria-label') : '',
    tokens: {
      fg: getComputedStyle(document.documentElement).getPropertyValue('--foreground').trim(),
      bg: getComputedStyle(document.documentElement).getPropertyValue('--background').trim(),
      muted: getComputedStyle(document.documentElement).getPropertyValue('--muted-foreground').trim(),
      primary: getComputedStyle(document.documentElement).getPropertyValue('--primary').trim(),
      primaryFg: getComputedStyle(document.documentElement).getPropertyValue('--primary-foreground').trim(),
      success: getComputedStyle(document.documentElement).getPropertyValue('--success').trim(),
      warning: getComputedStyle(document.documentElement).getPropertyValue('--warning').trim(),
      danger: getComputedStyle(document.documentElement).getPropertyValue('--danger').trim(),
      glassTint: getComputedStyle(document.documentElement).getPropertyValue('--glass-tint').trim(),
    },
  };
}"""


def state_assertions(state: str, p: dict) -> tuple[bool, dict]:
    surf = p["surface"]
    ok = True
    if p["scrollW"] > p["innerW"] + 1:
        ok = False
    if p["floatWrap"]:
        r = p["floatWrap"]
        if r["left"] < -1 or r["right"] > p["innerW"] + 1:
            ok = False
    if p["quickWrap"]:
        r = p["quickWrap"]
        if r["left"] < -1 or r["right"] > p["innerW"] + 1:
            ok = False
    if p["centerWin"]:
        r = p["centerWin"]
        if r["left"] < -1 or r["right"] > p["innerW"] + 1 or r["top"] < -1 or r["bottom"] > 980:
            ok = False
    if surf == "floating":
        if state == "idle-icon":
            ok = ok and p["floating"] and p["anchor"] and not p["bar"]
        elif state == "idle-bar":
            ok = ok and p["floating"] and p["bar"] and not p["anchor"]
        elif state == "hidden":
            ok = ok and p["floating"] and not p["anchor"] and not p["bar"] and "Hidden (tray only)" in (p["canvasText"] or "")
        elif state == "listening":
            ok = ok and p["voice"] and not p["task"] and "Listening" in (p["canvasText"] or "")
        elif state == "partial":
            ok = ok and p["voice"] and "帮我把记事本里的内容保存" in p["subPartial"] and not p["subFinal"]
        elif state == "final":
            ok = ok and p["anchor"] and "帮我把记事本里的内容保存为报告" in p["subFinal"] and not p["voice"]
        elif state == "speaking":
            ok = ok and p["voice"] and "Aivie is speaking" in (p["canvasText"] or "")
        elif state in ("running", "resumed"):
            ok = ok and p["task"] and "Type hello in Notepad" in p["taskText"] and "Checking the result" in p["taskText"] and not p["details"]
        elif state == "details":
            ok = ok and p["task"] and p["details"] and "Looking at the screen" in p["detailsText"] and "Checking the result" in p["detailsText"] and "observe:count" not in p["detailsText"]
        elif state == "running-listening":
            ok = ok and p["task"] and "Transcribing…" in p["taskText"] and "用 C 列而不是 B 列" in p["subPartial"]
        elif state == "bargein":
            ok = ok and p["task"] and "Interrupted" in p["taskText"] and "Type hello in Notepad" in p["taskText"] and "先停一下，改用 C 列" in p["subPartial"]
        elif state == "revise-pending":
            ok = ok and p["task"] and p["details"] and "Processing your change" in p["detailsText"]
        elif state == "revise-applied":
            ok = ok and p["task"] and p["details"] and "Change applied" in p["detailsText"]
        elif state == "revise-failed":
            ok = ok and p["task"] and p["details"] and p["error"] and "changed before your revision arrived" in p["errorText"]
        elif state == "paused":
            ok = ok and p["task"] and "Paused" in p["taskText"] and p["pausedLabel"] == "Resume"
        elif state == "stopped":
            ok = ok and p["anchor"] and not p["task"] and not p["result"] and not p["error"]
        elif state == "queued":
            ok = ok and p["task"] and "Queued" in p["taskText"]
        elif state == "awaiting-confirm":
            ok = ok and p["task"] and "Waiting for your approval" in p["taskText"]
        elif state == "completed":
            ok = ok and p["result"] and "Typed hello in Notepad and verified the text." in p["resultText"] and p["anchor"]
        elif state == "error":
            ok = ok and p["error"] and "Could not find the Save button" in p["errorText"] and p["anchor"]
        elif state == "disconnected":
            ok = ok and p["error"] and "Engine is not ready" in p["errorText"]
        elif state == "reduced-motion":
            ok = ok and p["task"] and p["reduce"] == "true" and "把这一列改成日期格式" in p["subPartial"]
        elif state == "solid-material":
            ok = ok and p["task"] and p["material"] == "solid"
    elif surf == "quick":
        if state == "input-empty":
            ok = ok and p["commandBar"] and p["taValue"] == "" and p["sendDisabled"] is True
        elif state == "input-typing":
            ok = ok and p["commandBar"] and p["taValue"] == "Check the latest report and save it" and p["sendDisabled"] is False
        elif state == "input-ime":
            ok = ok and p["commandBar"] and p["taValue"] == "nǐ hǎo"
        elif state == "input-multiline":
            ok = ok and p["commandBar"] and "meeting notes" in p["taValue"] and (p["taHeight"] or 0) > 40
    elif surf == "center":
        if state == "onboarding":
            ok = ok and p["onboarding"] and not p["center"]
        else:
            expect_heading = {"appearance": "Appearance", "history": "History", "models": "Models", "privacy": "Privacy"}.get(state, "")
            ok = ok and p["center"] and p["heading"] == expect_heading
    return ok, {"surface": surf, "dark": p["dark"], "scrollW": p["scrollW"], "innerW": p["innerW"], "heading": p["heading"]}


async def select_state(page, surface: str, state: str) -> None:
    await page.select_option("[data-testid=preview-surface]", surface)
    await page.wait_for_timeout(180)
    await page.select_option("[data-testid=preview-state]", state)
    await page.wait_for_timeout(420)


async def main() -> int:
    if not PREVIEW.is_file():
        print(f"missing preview build: {PREVIEW}")
        return 2
    if not EDGE:
        print("Microsoft Edge executable not found")
        return 2
    network: list[str] = []
    page_errors: list[str] = []
    console_errors: list[str] = []
    summaries: list[dict] = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=EDGE, headless=True)
        ctx = await browser.new_context(viewport={"width": 1440, "height": 980}, device_scale_factor=1)
        page = await ctx.new_page()
        page.on("request", lambda r: network.append(r.url))
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        await page.goto(PREVIEW.as_uri())
        await page.wait_for_timeout(600)

        # Enumerate fixture states by surface from the rendered toolbar.
        states_by_surface: dict[str, list[str]] = {}
        for surf in ("floating", "quick", "center"):
            await page.select_option("[data-testid=preview-surface]", surf)
            await page.wait_for_timeout(150)
            values = await page.eval_on_selector("[data-testid=preview-state]", "el => Array.from(el.options).map(o => o.value)")
            states_by_surface[surf] = values

        # 1. All states in light theme.
        for surf, states in states_by_surface.items():
            for state in states:
                await page.select_option("[data-testid=preview-surface]", surf)
                await page.wait_for_timeout(120)
                await page.select_option("[data-testid=preview-state]", state)
                await page.wait_for_timeout(480 if surf == "quick" else 360)
                # Motion keeps the previous capsule mounted while it exits.
                # Wait for the final-only frame before sampling; a stuck
                # transition still fails the original assertion below.
                if state == "final":
                    for _ in range(12):
                        if not (await page.evaluate(PROBE_JS))["voice"]:
                            break
                        await page.wait_for_timeout(100)
                probe = await page.evaluate(PROBE_JS)
                ok, info = state_assertions(state, probe)
                path = OUT / f"light-{state}.png"
                await page.screenshot(path=str(path))
                screenshots.append(path.name)
                check(
                    f"state_light_{state}",
                    ok and probe["state"] == state and probe["dark"] is False,
                    {**info, "state": probe["state"]},
                )
                summaries.append({"state": state, "surface": surf, "light": probe})

        # 2. Dark theme representative coverage.
        dark_states = [
            ("floating", "idle-icon"),
            ("floating", "running"),
            ("floating", "details"),
            ("floating", "partial"),
            ("floating", "error"),
            ("floating", "disconnected"),
            ("floating", "reduced-motion"),
            ("floating", "solid-material"),
            ("quick", "input-typing"),
            ("center", "appearance"),
            ("center", "history"),
            ("center", "privacy"),
            ("center", "onboarding"),
        ]
        await page.select_option("[data-testid=preview-theme]", "dark")
        await page.select_option("[data-testid=preview-bg]", "dark")
        await page.wait_for_timeout(200)
        for surf, state in dark_states:
            await page.select_option("[data-testid=preview-surface]", surf)
            await page.wait_for_timeout(150)
            await page.select_option("[data-testid=preview-state]", state)
            await page.wait_for_timeout(480 if surf == "quick" else 360)
            probe = await page.evaluate(PROBE_JS)
            ok, info = state_assertions(state, probe)
            path = OUT / f"dark-{state}.png"
            await page.screenshot(path=str(path))
            screenshots.append(path.name)
            check(f"state_dark_{state}", ok and probe["dark"] is True, {**info, "dark": probe["dark"]})

        # Busy wallpaper + DPI simulation sample (dark floating task capsule).
        await page.select_option("[data-testid=preview-surface]", "floating")
        await page.wait_for_timeout(150)
        await page.select_option("[data-testid=preview-state]", "running-listening")
        await page.select_option("[data-testid=preview-bg]", "busy")
        await page.select_option("[data-testid=preview-dpi]", "125")
        await page.wait_for_timeout(450)
        probe_busy = await page.evaluate(PROBE_JS)
        path = OUT / "busy-dpi125-running-listening-dark.png"
        await page.screenshot(path=str(path))
        screenshots.append(path.name)
        check(
            "busy_wallpaper_and_dpi_simulation",
            probe_busy["zoom"] in ("1.25", "125%") and probe_busy["task"] is True and probe_busy["scrollW"] <= probe_busy["innerW"] + 1,
            {"zoom": probe_busy["zoom"], "scrollW": probe_busy["scrollW"], "innerW": probe_busy["innerW"]},
        )
        await page.select_option("[data-testid=preview-dpi]", "100")
        await page.select_option("[data-testid=preview-bg]", "light")

        # 3. WCAG AA token contrast (light + dark).
        contrast_info = {}
        contrast_ok = True
        await page.select_option("[data-testid=preview-theme]", "light")
        await page.select_option("[data-testid=preview-surface]", "center")
        await page.wait_for_timeout(150)
        await page.select_option("[data-testid=preview-state]", "appearance")
        await page.wait_for_timeout(400)
        for theme in ("light", "dark"):
            await page.select_option("[data-testid=preview-theme]", theme)
            await page.wait_for_timeout(420)
            probe = await page.evaluate(PROBE_JS)
            t = probe["tokens"]
            fg, bg, mut = parse_color(t["fg"]), parse_color(t["bg"]), parse_color(t["muted"])
            prim, pfg = parse_color(t["primary"]), parse_color(t["primaryFg"])
            succ, warn, dang = parse_color(t["success"]), parse_color(t["warning"]), parse_color(t["danger"])
            glass_over = composite_over(t["glassTint"], (0, 0, 0) if theme == "light" else (255, 255, 255))
            ratios = {
                "fg_bg": round(contrast(fg, bg), 2),
                "muted_bg": round(contrast(mut, bg), 2),
                "primary_white": round(contrast(pfg, prim), 2),
                "success_bg": round(contrast(succ, bg), 2),
                "warning_bg": round(contrast(warn, bg), 2),
                "danger_bg": round(contrast(dang, bg), 2),
                "muted_glass_worst": round(contrast(mut, glass_over), 2),
            }
            contrast_info[theme] = ratios
            if min(ratios.values()) < 4.5:
                contrast_ok = False
        check("token_contrast_wcag_aa", contrast_ok, contrast_info)

        # 4. Theme/language/dpi controls + mock interactions + real Chromium IME.
        await page.select_option("[data-testid=preview-theme]", "light")
        await page.wait_for_timeout(300)
        await page.select_option("[data-testid=preview-lang]", "zh-CN")
        await page.wait_for_timeout(400)
        zh_heading = await page.locator("[data-testid=center-page] h1").inner_text()
        zh_bg = await page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--background').trim()")
        await page.select_option("[data-testid=preview-lang]", "en")
        await page.wait_for_timeout(300)
        check("language_switch_updates_control_center", zh_heading == "外观", {"heading_zh": zh_heading, "bg_token": zh_bg})

        await select_state(page, "floating", "idle-icon")
        await page.locator("[data-testid=idle-anchor]").click()
        await page.wait_for_timeout(500)
        after_click = await page.evaluate(PROBE_JS)
        await page.locator("[data-testid=command-textarea]").fill("Open Notepad and type hello")
        await page.wait_for_timeout(150)
        await page.locator("[data-testid=command-textarea]").press("Enter")
        await page.wait_for_timeout(600)
        after_submit = await page.evaluate(PROBE_JS)
        path = OUT / "interaction-submit-running.png"
        await page.screenshot(path=str(path))
        screenshots.append(path.name)
        check(
            "idle_anchor_opens_command_bar_and_submit_runs_mock_task",
            after_click["surface"] == "quick" and after_submit["surface"] == "floating" and after_submit["task"] and "Open Notepad and type hello" in after_submit["taskText"],
            {"after_click_surface": after_click["surface"], "after_submit_surface": after_submit["surface"], "task": after_submit["taskText"][:80]},
        )

        # Real Chromium IME composition: Enter while composing must not submit.
        await select_state(page, "quick", "input-empty")
        ta = page.locator("[data-testid=command-textarea]")
        await ta.focus()
        cdp = await ctx.new_cdp_session(page)
        ime_error = ""
        try:
            await cdp.send("Input.imeSetComposition", {"text": "nihao", "selectionStart": 5, "selectionEnd": 5})
            await page.wait_for_timeout(120)
            await cdp.send("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 229, "nativeVirtualKeyCode": 229})
            await cdp.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 229, "nativeVirtualKeyCode": 229})
            await page.wait_for_timeout(350)
            ime_probe = await page.evaluate(PROBE_JS)
            await cdp.send("Input.imeSetComposition", {"text": "", "selectionStart": 0, "selectionEnd": 0})
            ime_ok = ime_probe["surface"] == "quick" and ime_probe["commandBar"] and not ime_probe["task"]
        except Exception as exc:  # noqa: BLE001
            ime_error = f"{type(exc).__name__}: {exc}"
            ime_probe = {}
            ime_ok = False
        check(
            "chromium_ime_composition_enter_does_not_submit",
            ime_ok,
            {"value": ime_probe.get("taValue"), "surface": ime_probe.get("surface"), "error": ime_error},
        )

        # 5. Overlay canvas preview (synthetic annotations, click-through, TTL).
        op = await ctx.new_page()
        await op.add_init_script("window.ipc = { postMessage() {} };")
        await op.set_viewport_size({"width": 1280, "height": 800})
        await op.goto(OVERLAY.as_uri())
        await op.wait_for_timeout(250)
        await op.evaluate("""() => {
          document.body.style.background = 'linear-gradient(135deg, #dbe7f5, #eef4fa 45%, #d9f0ee)';
          window.__overlay.clearAnnotations(1, 0);
          const list = [
            { annotation_id: 'a1', seq: 1, kind: 'outline', style: 'accent', label: 'Save button', rect: { x: 420, y: 260, w: 180, h: 44 } },
            { annotation_id: 'a2', seq: 2, kind: 'highlight', style: 'info', label: '', rect: { x: 640, y: 340, w: 220, h: 120 } },
            { annotation_id: 'a3', seq: 3, kind: 'arrow', style: 'success', label: 'Click here', rect: { x: 180, y: 480, w: 160, h: 60 } },
            { annotation_id: 'a4', seq: 4, kind: 'pointer', style: 'accent', label: 'Type here', rect: { x: 820, y: 520, w: 200, h: 52 } },
            { annotation_id: 'a5', seq: 5, kind: 'region', style: 'warning', label: '', rect: { x: 80, y: 160, w: 280, h: 180 } },
            { annotation_id: 'a6', seq: 6, kind: 'text', style: 'danger', label: 'Read this first', rect: { x: 500, y: 640, w: 10, h: 10 } },
          ];
          list.forEach((x) => window.__overlay.upsert({ ...x, generation: 1, ttl_ms: 1800 }));
          return true;
        }""")
        await op.wait_for_timeout(500)
        oprobe = await op.evaluate("""() => ({
          test: window.__overlay.selfTest(),
          bodyPe: getComputedStyle(document.body).pointerEvents,
          canvasPe: getComputedStyle(document.getElementById('c')).pointerEvents,
        })""")
        await op.wait_for_timeout(150)
        path = OUT / "overlay-annotations.png"
        await op.screenshot(path=str(path))
        screenshots.append(path.name)
        await op.wait_for_timeout(1900)
        oafter = await op.evaluate("window.__overlay.selfTest()")
        check(
            "overlay_canvas_unified_annotations_clickthrough_and_ttl",
            oprobe["test"]["annotations"] == 6
            and sorted(oprobe["test"]["kinds"]) == ["arrow", "highlight", "outline", "pointer", "region", "text"]
            and oprobe["bodyPe"] == "none"
            and oprobe["canvasPe"] == "none"
            and oafter["annotations"] == 0,
            {"before": oprobe, "after": oafter},
        )
        await op.close()

        # 6. Trusted confirmation card — solid Aivie Glass style (light + dark).
        confirm_src = CONFIRM.read_text(encoding="utf-8")
        composed = confirm_src.replace("/*__PUPPERTINO_CSS__*/", PUPPERTINO.read_text(encoding="utf-8"))
        composed = composed.replace("/*__CONFIRM_APPLE_CSS__*/", CONFIRM_APPLE.read_text(encoding="utf-8"))
        composed = composed.replace('<body class="p-type">', '<body class="p-type"><script>window.ipc={postMessage(){}};</script>', 1)
        inject = """<script>
          document.documentElement.setAttribute('data-ui-style','aivie');
          document.documentElement.setAttribute('data-theme','light');
          document.getElementById('card').classList.add('show');
          document.getElementById('summary').textContent='Click Save in Notepad and write report.txt';
          document.getElementById('ffTitleText').textContent='Aivie needs your confirmation';
          document.getElementById('cancel').textContent='Cancel';
          document.getElementById('approve').textContent='Approve Now';
          document.getElementById('ff-hint').textContent='Esc twice stops everything. No answer within the countdown is a no.';
        </script>"""
        composed = composed.replace("</body>", inject + "</body>")
        cp = await ctx.new_page()
        await cp.set_viewport_size({"width": 380, "height": 210})
        await cp.set_content(composed, wait_until="load")
        await cp.wait_for_timeout(250)
        clight = await cp.evaluate("""() => ({
          bodyBg: getComputedStyle(document.body).backgroundColor,
          approveBg: getComputedStyle(document.getElementById('approve')).backgroundColor,
          approveColor: getComputedStyle(document.getElementById('approve')).color,
          cancelColor: getComputedStyle(document.getElementById('cancel')).color,
          shown: document.getElementById('card').classList.contains('show'),
          overflowX: document.documentElement.scrollWidth - window.innerWidth,
        })""")
        path = OUT / "confirm-aivie-light.png"
        await cp.screenshot(path=str(path))
        screenshots.append(path.name)
        await cp.evaluate("""() => {
          document.documentElement.setAttribute('data-theme','dark');
        }""")
        await cp.wait_for_timeout(160)
        cdark = await cp.evaluate("""() => ({
          bodyBg: getComputedStyle(document.body).backgroundColor,
          approveBg: getComputedStyle(document.getElementById('approve')).backgroundColor,
          approveColor: getComputedStyle(document.getElementById('approve')).color,
        })""")
        path = OUT / "confirm-aivie-dark.png"
        await cp.screenshot(path=str(path))
        screenshots.append(path.name)
        await cp.close()
        contrast_confirm_light = contrast(parse_color(clight["approveColor"]), parse_color(clight["approveBg"]))
        contrast_confirm_dark = contrast(parse_color(cdark["approveColor"]), parse_color(cdark["approveBg"]))
        check(
            "trusted_confirm_card_aivie_solid_high_readability",
            clight["shown"] is True
            and clight["bodyBg"] == "rgb(248, 250, 252)"
            and cdark["bodyBg"] == "rgb(23, 25, 29)"
            and clight["overflowX"] <= 1
            and contrast_confirm_light >= 4.5
            and contrast_confirm_dark >= 4.5,
            {"light": clight, "dark": cdark, "contrast_light": round(contrast_confirm_light, 2), "contrast_dark": round(contrast_confirm_dark, 2)},
        )

        await browser.close()

    # 7. No network requests / runtime errors.
    bad_requests = [u for u in network if not (u.startswith("file://") or u.startswith("data:") or u == "about:blank")]
    check("no_external_network_requests_from_preview", len(bad_requests) == 0, {"requests": sorted(set(network))[:12], "bad": bad_requests[:5]})
    check("preview_runs_without_page_or_console_errors", len(page_errors) == 0 and len(console_errors) == 0, {"page_errors": page_errors[:5], "console_errors": console_errors[:5]})

    failed = [c for c in checks if c["required"] and not c["ok"]]
    status = "pass" if not failed else "fail"
    ev = {
        "schema_version": 1,
        "date": datetime.date.today().isoformat(),
        "kind": "v3.3-ui-preview-smoke",
        "status": status,
        "summary": {
            "checks": len(checks),
            "passed": sum(1 for c in checks if c["ok"]),
            "failed": [c["name"] for c in failed],
            "screenshots": len(screenshots),
        },
        "command": " ".join(sys.argv),
        "states": summaries,
        "checks": checks,
        "screenshots": screenshots,
        "network_requests": sorted(set(network)),
        "limitations": [
            "Preview uses deterministic fixtures and an in-memory mock bridge; no real microphone, desktop, OpenCode or model API is called.",
            "Browser screenshots cannot prove native DWM Acrylic/Mica, WS_EX_TRANSPARENT click-through, focus or DPI behavior; those rely on Rust tests and the real-host smoke.",
            "The overlay preview runs the real overlay.html canvas code in a normal page with a synthetic background; the native overlay window remains covered by Rust tests.",
            "The confirmation preview checks the solid Aivie card layout/tokens and contrast; safety invariants are covered by the existing Rust/Python tests.",
        ],
    }
    (OUT / "evidence.json").write_text(json.dumps(ev, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"checks: {ev['summary']['passed']}/{len(checks)} passed; screenshots: {len(screenshots)}")
    print("evidence:", OUT / "evidence.json")
    if failed:
        print("FAILED:", ", ".join(c["name"] for c in failed))
    return 0 if status == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
