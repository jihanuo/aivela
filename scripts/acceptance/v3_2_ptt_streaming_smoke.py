#!/usr/bin/env python3
"""V3.2 local streaming push-to-talk acceptance (real brain + real model + real app).

Stage A — real brain process, real local model:
  * starts `freefall.cli serve` on a free loopback port with `--stt sherpa`
    (provider/decider fake, no keys in the environment, isolated HOME/APPDATA);
  * connects as a WebSocket client, sends 20 ms / 24 kHz PCM16 frames replayed
    from the Apache-2.0 bilingual streaming model's public fixture WAV through
    the same binary audio path the Windows app uses;
  * captures the real `session.created` (stt=sherpa, voice_local=true) and the
    real `live.transcript` partial/final events with arrival timestamps.

Stage B — real release app + real WebView2 UI, replaying Stage A's wire events:
  * starts the release aivela.exe with an isolated APPDATA / WebView2 profile,
    a unique AIVELA_INSTANCE_MUTEX and FREEFALL_BRAIN_URL pointing at a local
    replay WebSocket server (no Python brain of its own is started);
  * replays the exact `live.transcript` data objects captured from the real
    brain (partials then final);
  * verifies through CDP that the Voice page offers/selects "Local streaming —
    sherpa-onnx" (persisted setting stt=sherpa) and that the V3.1 floating
    window renders the partial subtitle, replaces it with the final subtitle,
    and takes screenshots.

Limitations (honest scope):
  * Stage A audio is a recorded public model fixture replayed as 20 ms frames,
    not a physical microphone capture; microphone levels/AEC and Windows device
    selection are covered separately/not claimed here.
  * Stage B replays the real brain's protocol events to the real host/UI; it
    does not press a physical talk key (PTT host wiring is covered by the
    V3.1 host smoke and Rust tests).
  * No cloud speech/planner, OpenCode or API key is used; nothing leaves
    loopback.
"""
from __future__ import annotations

import asyncio
import hashlib
import http.client
import json
import os
import pathlib
import struct
import subprocess
import sys
import tempfile
import time
import uuid

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import v3_ui_styles_smoke as base  # noqa: E402
from websockets.asyncio.client import connect as wsconnect  # noqa: E402
from websockets.asyncio.server import serve as ws_serve  # noqa: E402
from websockets.exceptions import ConnectionClosed  # noqa: E402

ROOT = HERE.parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from freefall.audio.sources import read_wav, resample  # noqa: E402
from freefall.audio.streaming import discover_sherpa_model  # noqa: E402

APP = pathlib.Path(os.environ.get("AIVELA_APP") or (ROOT / "clients" / "target" / "release" / "aivela.exe"))
BRAIN_PYTHON = pathlib.Path(
    os.environ.get("AIVELA_BRAIN_PYTHON") or r"D:\freefall\.venv\Scripts\python.exe"
)
OUT_DIR = ROOT / "docs" / "v3" / "runs" / "v3.2-ptt-streaming-2026-12-25"
OUT_DIR.mkdir(parents=True, exist_ok=True)
base.OUT_DIR = OUT_DIR


async def direct_targets(port: int):
    """GET /json from the local CDP port with no proxy (urllib on Windows
    otherwise hands loopback requests to the system HTTP proxy)."""

    def fetch():
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            conn.request("GET", "/json")
            resp = conn.getresponse()
            body = resp.read()
            if resp.status != 200:
                raise RuntimeError(f"CDP /json HTTP {resp.status}")
            return json.loads(body.decode("utf-8", errors="replace"))
        finally:
            conn.close()

    return await asyncio.to_thread(fetch)


base.targets = direct_targets


async def cdp_call(ws, method: str, params: dict | None = None):
    ident = base._ID[0] + 1
    base._ID[0] += 1
    await ws.send(json.dumps({"id": ident, "method": method, "params": params or {}}))
    while True:
        msg = json.loads(await ws.recv())
        if msg.get("id") == ident:
            return msg.get("result", {})


async def insert_text(ws, text: str) -> None:
    await cdp_call(ws, "Input.insertText", {"text": text})

HEADER = struct.Struct(">BdI")
CHUNK_BYTES = 480 * 2  # 20 ms mono PCM16 at 24 kHz
checks: list[dict] = []
screenshots: list[str] = []


def check(name: str, ok: bool, details=None, required: bool = True) -> None:
    checks.append({"name": name, "ok": bool(ok), "required": required, "details": details if details is not None else {}})
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}")


def clean_env(tmp: pathlib.Path, *, pythonpath: str | None = None, isolate_home: bool = True) -> dict:
    env = dict(os.environ)
    for key in list(env):
        ku = key.upper()
        if ku.startswith("FREEFALL_") or ku.startswith("AIVELA_") or ku.endswith("_API_KEY") or ku in (
            "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "DEEPSEEK_API_KEY",
            "DEEPGRAM_API_KEY", "DASHSCOPE_API_KEY", "OPENROUTER_API_KEY",
        ):
            env.pop(key, None)
    if isolate_home:
        home = tmp / "home"
        home.mkdir(parents=True, exist_ok=True)
        for name, value in (
            ("HOME", home),
            ("USERPROFILE", home),
            ("APPDATA", tmp / "appdata"),
            ("LOCALAPPDATA", tmp / "localappdata"),
            ("TEMP", tmp / "temp"),
            ("TMP", tmp / "temp"),
        ):
            pathlib.Path(value).mkdir(parents=True, exist_ok=True)
            env[name] = str(value)
    if pythonpath:
        env["PYTHONPATH"] = pythonpath
    else:
        env.pop("PYTHONPATH", None)
    return env


def brain_cli(port: int) -> list[str]:
    return [
        str(BRAIN_PYTHON), "-m", "freefall.cli", "serve",
        "--host", "127.0.0.1", "--port", str(port),
        "--provider", "fake", "--decider", "fake", "--stt", "sherpa",
    ]


async def read_events(ws, events: list[tuple[float, dict]], stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            raw = await asyncio.wait_for(ws.recv(), 0.2)
        except asyncio.TimeoutError:
            continue
        except ConnectionClosed:
            return
        if isinstance(raw, str):
            try:
                events.append((time.perf_counter(), json.loads(raw)))
            except ValueError:
                pass


async def wait_listening(proc: subprocess.Popen, log_path: pathlib.Path, timeout_s: float = 25.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        try:
            if "brain listening on ws://" in log_path.read_text(encoding="utf-8", errors="replace"):
                return True
        except OSError:
            pass
        await asyncio.sleep(0.15)
    return False


async def stage_a(tmp: pathlib.Path) -> dict:
    """Real brain process + real sherpa-onnx model over real WebSocket audio."""
    print("Stage A: real brain process + real local streaming model")
    model = discover_sherpa_model()
    if model is None:
        raise AssertionError("bilingual sherpa model is not installed (D:\\tools\\sherpa-onnx)")
    wav = pathlib.Path(model["dir"]) / "test_wavs" / "1.wav"
    pcm, rate = read_wav(wav)
    pcm24 = resample(pcm, rate, 24000)
    duration_s = (len(pcm24) // 2) / 24000.0

    brain_tmp = tmp / "brain"
    brain_tmp.mkdir(parents=True, exist_ok=True)
    log_path = brain_tmp / "brain.log"
    port = base.free_port()
    env = clean_env(brain_tmp, pythonpath=str(SRC))
    log = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        brain_cli(port), env=env, cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    result: dict = {
        "brain_port": port,
        "brain_command": [pathlib.Path(p).name for p in brain_cli(port)],
        "model_dir": model["dir"],
        "audio_fixture": "test_wavs/1.wav",
        "audio_seconds": round(duration_s, 3),
        "audio_sample_rate": 24000,
        "chunks": (len(pcm24) + CHUNK_BYTES - 1) // CHUNK_BYTES,
    }
    try:
        listening = await wait_listening(proc, log_path)
        if not listening:
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-3000:]
            raise AssertionError(f"brain did not start listening; log tail:\n{tail}")
        created = None
        raw_events: list[tuple[float, dict]] = []
        async with wsconnect(f"ws://127.0.0.1:{port}/v1/session", max_size=8 << 20, proxy=None, open_timeout=5) as ws:
            await ws.send(json.dumps({
                "type": "session.create",
                "data": {
                    "client": "aivela-v3.2-ptt-smoke",
                    "modes": ["dry-run"], "mode": "dry-run", "input_backend": "dry-run",
                    "displays": [], "capabilities": [], "platform": "windows",
                },
            }))
            deadline = time.perf_counter() + 10
            while created is None and time.perf_counter() < deadline:
                raw = await asyncio.wait_for(ws.recv(), max(0.1, deadline - time.perf_counter()))
                if isinstance(raw, str):
                    ev = json.loads(raw)
                    if ev.get("type") == "session.created":
                        created = ev
            if created is None:
                raise AssertionError("no session.created from brain")
            # Let the background model warm-up finish so the first chunk is not
            # paying recognizer construction (session.create starts warm_speech).
            await asyncio.sleep(1.5)
            stop = asyncio.Event()
            reader = asyncio.create_task(read_events(ws, raw_events, stop))
            audio_start = time.perf_counter()
            for idx, off in enumerate(range(0, len(pcm24), CHUNK_BYTES)):
                await ws.send(HEADER.pack(2, idx * 0.02, idx + 1) + pcm24[off:off + CHUNK_BYTES])
                delay = (audio_start + (idx + 1) * 0.02) - time.perf_counter()
                if delay > 0:
                    await asyncio.sleep(delay)
            release_at = time.perf_counter()
            await ws.send(json.dumps({"type": "input.audio.end", "data": {}}))
            final_seen = None
            deadline = time.perf_counter() + 15
            while time.perf_counter() < deadline:
                for at, ev in raw_events:
                    if ev.get("type") == "live.transcript" and (ev.get("data") or {}).get("final") is True:
                        final_seen = (at, ev)
                        break
                if final_seen:
                    break
                await asyncio.sleep(0.05)
            # A little longer to prove no partial arrives after the final.
            await asyncio.sleep(0.45)
            stop.set()
            reader.cancel()
            try:
                await reader
            except (asyncio.CancelledError, Exception):
                pass
        transcripts = [
            {"at": round(at, 4), "data": ev.get("data") or {}}
            for at, ev in raw_events
            if ev.get("type") == "live.transcript"
        ]
        partials = [t for t in transcripts if not t["data"].get("final")]
        finals = [t for t in transcripts if t["data"].get("final") is True]
        final_index = next((i for i, t in enumerate(transcripts) if t["data"].get("final") is True), -1)
        after_final = transcripts[final_index + 1:] if final_index >= 0 else transcripts
        created_data = created.get("data") or {}
        final_text = finals[0]["data"].get("text", "") if finals else ""
        result.update({
            "session_created": {
                "stt": created_data.get("stt"),
                "voice_local": created_data.get("voice_local"),
                "provider": created_data.get("provider"),
                "decider": created_data.get("decider"),
            },
            "transcript_count": len(transcripts),
            "partial_count": len(partials),
            "final_count": len(finals),
            "final_text": final_text,
            "partial_texts": [p["data"].get("text", "") for p in partials][:8],
            "first_partial_after_audio_start_ms": round((partials[0]["at"] - audio_start) * 1000, 1) if partials else None,
            "final_after_release_ms": round((finals[0]["at"] - release_at) * 1000, 1) if finals else None,
            "transcript_events": transcripts,
            "brain_log_tail": log_path.read_text(encoding="utf-8", errors="replace")[-2000:],
        })
        check("brain_started_on_loopback_with_sherpa", listening, {"port": port})
        check(
            "session_created_reports_local_streaming_stt",
            created_data.get("stt") == "sherpa" and created_data.get("voice_local") is True,
            {"stt": created_data.get("stt"), "voice_local": created_data.get("voice_local")},
        )
        check("real_brain_emits_partial_transcripts_while_speaking", len(partials) >= 1, {"partial_count": len(partials)})
        check(
            "real_brain_emits_one_final_after_partials",
            len(finals) == 1 and final_index == len(transcripts) - 1 and not after_final,
            {"final_count": len(finals), "events": len(transcripts)},
        )
        check(
            "real_model_final_text_matches_bilingual_fixture",
            bool(final_text) and any(token in final_text for token in ("ALWAYS", "第一种", "什么")),
            {"final_text": final_text},
        )
        return result
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=6)
            except Exception:
                proc.kill()
                try:
                    proc.wait(timeout=4)
                except Exception:
                    pass
        log.close()


class ReplayBrain:
    """Minimal loopback WebSocket brain for the real host: session.created,
    label, then the exact live.transcript data captured in Stage A."""

    def __init__(self, created_data: dict, transcript_data: list[dict]):
        self.created_data = dict(created_data)
        self.transcript_data = transcript_data
        self.trigger = asyncio.Event()
        self.connected = asyncio.Event()
        self.sent: list[dict] = []
        self.create_received: dict | None = None
        self.ts = 0.0

    def envelope(self, kind: str, data: dict, ident: str) -> dict:
        self.ts += 0.1
        return {"type": kind, "id": ident, "session": "s_replay", "ts": round(self.ts, 3), "data": data}

    async def handler(self, ws):
        try:
            raw = await asyncio.wait_for(ws.recv(), 8)
            try:
                first = json.loads(raw) if isinstance(raw, str) else None
            except ValueError:
                first = None
            if isinstance(first, dict) and first.get("type") == "session.create":
                self.create_received = first
            created = self.envelope(
                "session.created",
                {
                    "session": "s_replay",
                    "brain": "freefall/0.2",
                    "provider": self.created_data.get("provider") or "fake",
                    "decider": self.created_data.get("decider") or "fake",
                    "stt": self.created_data.get("stt") or "sherpa",
                    "voice_local": self.created_data.get("voice_local", True),
                },
                "evt_created",
            )
            await ws.send(json.dumps(created))
            await ws.send(json.dumps(self.envelope("computer.label.updated", {"label": "Listening"}, "evt_label")))
            self.connected.set()

            async def sender():
                await self.trigger.wait()
                await asyncio.sleep(0.35)
                for i, data in enumerate(self.transcript_data):
                    ev = self.envelope("live.transcript", data, f"evt_t{i + 1}")
                    await ws.send(json.dumps(ev, ensure_ascii=False))
                    self.sent.append(ev)
                    await asyncio.sleep(0.35 if data.get("final") is True else 0.75)

            send_task = asyncio.create_task(sender())
            try:
                async for _ in ws:
                    pass
            except ConnectionClosed:
                pass
            finally:
                send_task.cancel()
                try:
                    await send_task
                except (asyncio.CancelledError, Exception):
                    pass
        except (ConnectionClosed, asyncio.TimeoutError):
            pass


def app_settings() -> dict:
    return {
        "backend": "native",
        "provider": "demo",
        "model": "demo",
        "stt": "sherpa",
        "mode": "dry-run",
        "private_app": "",
        "idle_visibility": "icon",
        "onboarded": True,
        "start_in_background": True,
        "voice_replies": False,
        "live_speak": False,
        "theme": "light",
        "language": "en",
        "reduced_motion": False,
    }


async def stage_b(tmp: pathlib.Path, created_data: dict, transcripts: list[dict]) -> dict:
    """Real release app + real WebView2, replaying Stage A's wire events."""
    print("Stage B: real app + WebView2 UI with recorded real-brain transcript events")
    # Send one early partial, one later partial, and the final (the real
    # brain can produce many partials; two distinct partials + final prove the
    # replacement behavior without stretching the replay).
    partials = [t["data"] for t in transcripts if not t["data"].get("final")]
    finals = [t["data"] for t in transcripts if t["data"].get("final") is True]
    if not partials or not finals:
        raise AssertionError("Stage A did not capture partials+final to replay")
    selected_partials = [partials[0]]
    final_text = finals[0].get("text", "")
    distinct = [
        p for p in partials[1:]
        if p.get("text") and p.get("text") != partials[0].get("text") and p.get("text") != final_text
    ]
    if distinct:
        selected_partials.append(distinct[len(distinct) // 2])
    replay_data = selected_partials + [finals[0]]

    replay = ReplayBrain(created_data, replay_data)
    replay_port = base.free_port()
    app_tmp = tmp / "app"
    app_tmp.mkdir(parents=True, exist_ok=True)
    appdata = app_tmp / "appdata"
    localappdata = app_tmp / "localappdata"
    webview = app_tmp / "webview"
    for p in (appdata / "Aivela", localappdata, webview):
        p.mkdir(parents=True, exist_ok=True)
    settings_path = appdata / "Aivela" / "settings.json"
    settings_path.write_text(json.dumps(app_settings(), indent=2), encoding="utf-8")
    cdp_port = base.free_port()
    log_path = app_tmp / "app.log"
    # Do not override USERPROFILE/HOME here: WebView2's CDP endpoint does not
    # listen when USERPROFILE points at a temp folder (checked in this round).
    env = clean_env(app_tmp, isolate_home=False)
    env["APPDATA"] = str(appdata)
    env["LOCALAPPDATA"] = str(localappdata)
    env["WEBVIEW2_USER_DATA_FOLDER"] = str(webview)
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--remote-debugging-port={cdp_port}"
    env["AIVELA_INSTANCE_MUTEX"] = "Local\\AivelaV32Ptt-" + uuid.uuid4().hex
    env["FREEFALL_BRAIN_URL"] = f"ws://127.0.0.1:{replay_port}/v1/session"
    app = None
    log = None
    mgr = prim = None
    result: dict = {
        "replay_port": replay_port,
        "cdp_port": cdp_port,
        "replay_data": replay_data,
        "settings_stt": "sherpa",
    }
    async with ws_serve(replay.handler, "127.0.0.1", replay_port, max_size=16 << 20, origins=[None]):
        log = open(log_path, "w", encoding="utf-8")
        app = subprocess.Popen([str(APP)], env=env, cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT)
        try:
            mgr = await base.connect_target(cdp_port, "Aivela", 100, 0.25)
            if mgr is None:
                raise AssertionError("Aivela manager page did not appear")
            prim = await base.connect_target(cdp_port, "Aivela Floating", 80, 0.25)
            if prim is None:
                raise AssertionError("Aivela Floating page did not appear")
            center_ok = await base.wait_js(mgr, "!!document.querySelector('[data-testid=center-app]')", 12.0)
            float_ok = await base.wait_js(prim, "!!document.querySelector('[data-testid=floating-stage]')", 10.0)
            check("center_and_floating_v31_ui_ready", bool(center_ok) and bool(float_ok), {"center": bool(center_ok), "floating": bool(float_ok)})

            # Voice page: the persisted local streaming STT is offered/selected.
            await base.eval_js(mgr, """(() => {
              const b = Array.from(document.querySelectorAll('[data-sidebar=menu-button]')).find(x => x.textContent.includes('Voice'));
              b.click(); return true;
            })()""")
            voice_ok = await base.wait_js(mgr, "(document.querySelector('[data-testid=center-page] h1')||{}).textContent === 'Voice'", 5.0)
            await asyncio.sleep(0.35)
            voice = json.loads(await base.eval_js(mgr, """JSON.stringify({
              trigger: (document.querySelector('[aria-label="Speech-to-text"]')||{}).textContent || '',
              page: document.querySelector('[data-testid=center-page]').innerText
            })"""))
            check(
                "voice_page_shows_local_streaming_sherpa_selected",
                bool(voice_ok) and "sherpa-onnx" in voice["trigger"] and "Audio stays on this PC" in voice["page"],
                {"trigger": voice["trigger"].strip()},
            )
            screenshots.append((await base.shot(mgr, "center-voice-sherpa.png")).name)

            # The host connects to its brain lazily on the first request. Open
            # the real Command Bar, type a ping and submit it through the UI;
            # that makes the Rust worker perform session.create -> replay.
            await base.eval_js(mgr, "window.ipc.postMessage(JSON.stringify({cmd:'open_quick'})); true")
            quick = await base.connect_target(cdp_port, "Aivela Floating Quick", 40, 0.25)
            quick_ok = bool(quick) and bool(
                await base.wait_js(quick, "!!document.querySelector('[data-testid=command-textarea]')", 6.0)
            )
            if quick_ok:
                await base.eval_js(quick, "document.querySelector('[data-testid=command-textarea]').focus(); true")
                await insert_text(quick, "ping")
                send_ok = await base.wait_js(quick, "!document.querySelector('[data-testid=send-button]').disabled", 5.0)
                if send_ok:
                    await base.eval_js(quick, "document.querySelector('[data-testid=send-button]').click(); true")
                quick_ok = bool(send_ok)
            check("command_bar_submit_sent_to_replay_brain", quick_ok, {"quick": quick_ok})
            connected = False
            try:
                await asyncio.wait_for(replay.connected.wait(), 12)
                connected = True
            except asyncio.TimeoutError:
                pass
            created_ok = connected and bool(replay.create_received and replay.create_received.get("type") == "session.create")
            check(
                "app_connects_to_loopback_brain_with_session_create",
                connected and created_ok,
                {"connected": connected, "create_type": (replay.create_received or {}).get("type")},
            )

            # Replay the real brain's transcript events to the floating window.
            replay.trigger.set()
            first_partial_text = selected_partials[0].get("text", "")
            partial_shown = await base.wait_js(
                prim,
                "(() => { const el = document.querySelector('[data-testid=subtitle-partial]');"
                f" return !!el && el.innerText.includes({json.dumps(first_partial_text, ensure_ascii=False)}); }})()",
                8.0,
            )
            # Let the host's resize_pill settle before reading geometry/screenshot.
            await asyncio.sleep(0.5)
            partial_info = json.loads(await base.eval_js(prim, """JSON.stringify({
              partial: (document.querySelector('[data-testid=subtitle-partial]')||{}).innerText || '',
              anyTranscript: !!document.querySelector('[data-testid=subtitle-strip]'),
              width: Math.round((document.querySelector('[data-testid=subtitle-strip]')||{getBoundingClientRect(){return {width:0}}}).getBoundingClientRect().width)
            })"""))
            check("floating_shows_live_partial_subtitle", bool(partial_shown) and bool(partial_info["anyTranscript"]), partial_info)
            screenshots.append((await base.shot(prim, "floating-ptt-partial.png")).name)

            final_shown = await base.wait_js(
                prim,
                "(() => { const el = document.querySelector('[data-testid=subtitle-final]');"
                f" return !!el && el.innerText.includes({json.dumps(final_text, ensure_ascii=False)}); }})()",
                10.0,
            )
            await asyncio.sleep(0.7)
            final_info = json.loads(await base.eval_js(prim, """JSON.stringify({
              final: (document.querySelector('[data-testid=subtitle-final]')||{}).innerText || '',
              partialGone: !document.querySelector('[data-testid=subtitle-partial]'),
              width: Math.round((document.querySelector('[data-testid=subtitle-strip]')||{getBoundingClientRect(){return {width:0}}}).getBoundingClientRect().width)
            })"""))
            check(
                "floating_replaces_partial_with_final_subtitle",
                bool(final_shown) and bool(final_info["partialGone"]) and "You" in final_info["final"],
                final_info,
            )
            # Regression: a w-fit subtitle was clamped to the idle window width
            # (66-102 px) and the host never resized it; w-max lets resize_pill
            # widen the floating window for the transcript.
            check(
                "subtitle_window_expands_for_long_transcript",
                final_info["width"] >= 200,
                {"width": final_info["width"]},
            )
            screenshots.append((await base.shot(prim, "floating-ptt-final.png")).name)
            result.update({
                "sent_events": replay.sent,
                "partial_seen": partial_info,
                "final_seen": final_info,
            })
            return result
        finally:
            if mgr is not None:
                try:
                    await base.eval_js(mgr, "window.ipc.postMessage(JSON.stringify({cmd:'quit'})); true")
                except Exception:
                    pass
            if app is not None:
                try:
                    app.wait(timeout=8)
                except Exception:
                    try:
                        app.terminate()
                        app.wait(timeout=4)
                    except Exception:
                        try:
                            app.kill()
                        except Exception:
                            pass
            if log is not None:
                log.close()


async def main() -> int:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="aivela-v32-ptt-"))
    evidence: dict = {
        "schema_version": 1,
        "date": "2026-12-25",
        "kind": "v3.2-ptt-streaming-smoke",
        "executable": str(APP),
        "executable_sha256": hashlib.sha256(APP.read_bytes()).hexdigest() if APP.is_file() else None,
        "brain_python": str(BRAIN_PYTHON),
        "command": " ".join(sys.argv),
        "checks": checks,
        "screenshots": screenshots,
        "limitations": [
            "Stage A replays the Apache-2.0 bilingual model's public fixture WAV as 20 ms / 24 kHz WebSocket frames; it is not a physical microphone capture, so mic device selection, levels and acoustic echo cancellation are not claimed.",
            "Stage B replays Stage A's real live.transcript wire data to the real host/WebView2 UI; no talk key or microphone is pressed in Stage B (PTT host input is covered by the V3.1 host smoke/Rust tests).",
            "No cloud speech/planner, OpenCode, API key or external network is used; only isolated loopback and temp profiles.",
        ],
    }
    try:
        a = await stage_a(tmp)
        evidence["stage_a"] = a
        b = await stage_b(tmp, a["session_created"], a["transcript_events"])
        evidence["stage_b"] = b
    except Exception as exc:
        evidence["error"] = f"{type(exc).__name__}: {exc}"
        check("smoke_completed_without_exception", False, {"error": evidence["error"]})
    status = "passed" if all(c["ok"] for c in checks if c["required"]) else "failed"
    evidence["status"] = status
    evidence["checks"] = checks
    evidence["screenshots"] = screenshots
    (OUT_DIR / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    passed = sum(1 for c in checks if c["ok"])
    print(f"\n{status.upper()}: {passed}/{len(checks)} checks; evidence -> {OUT_DIR / 'evidence.json'}")
    return 0 if status == "passed" else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
