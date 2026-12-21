#!/usr/bin/env python3
"""Low-budget DeepSeek official API smoke (task guide section 3.3).

Reads the key from AIVELA_DEEPSEEK_KEY_FILE (one non-empty line, never logged,
never put in argv) or from an already configured DEEPSEEK_API_KEY environment
variable. Runs one short text request, one tool-call + tool-result continuation
and one image-understanding request against a generated, non-sensitive image.
Optionally runs ASR on a supplied WAV (--asr-wav) and TTS (--tts, off by
default because it may be billed).

The JSON summary contains provider, model, HTTP status, latency, token usage
and test verdicts only: no Authorization header, key, request body, screenshot
or audio. One attempt per test; failures are reported, never retried against
another provider.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import pathlib
import sys
import time

import httpx

BASE = "https://api.deepseek.com/v1"
MODEL = "deepseek-flash"
PROVIDER = "deepseek"


def load_key() -> str:
    path = os.environ.get("AIVELA_DEEPSEEK_KEY_FILE")
    if path:
        p = pathlib.Path(path).expanduser().resolve(strict=True)
        if not p.is_file():
            raise ValueError("credential path must be a file")
        if p.stat().st_size > 4096:
            raise ValueError("credential file unexpectedly large")
        content = p.read_text(encoding="utf-8-sig").strip()
        if not content or len(content.splitlines()) != 1 or any(c.isspace() for c in content):
            raise ValueError("expected one nonempty API key line")
        return content
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key:
        raise RuntimeError("DeepSeek credential not configured (set AIVELA_DEEPSEEK_KEY_FILE or DEEPSEEK_API_KEY)")
    return key


def chat(client: httpx.Client, key: str, payload: dict) -> tuple[dict, dict]:
    t0 = time.perf_counter()
    r = client.post(
        f"{BASE}/chat/completions",
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
        json=payload,
        timeout=40.0,
    )
    dt = round(time.perf_counter() - t0, 3)
    record = {"provider": PROVIDER, "model": payload.get("model", MODEL), "status": r.status_code, "seconds": dt}
    if r.status_code >= 400:
        record["error"] = f"HTTP {r.status_code}"
        return record, {}
    body = r.json()
    record["usage"] = body.get("usage")
    return record, body


def text_smoke(client: httpx.Client, key: str) -> dict:
    rec, body = chat(
        client,
        key,
        {
            "model": MODEL,
            "messages": [{"role": "user", "content": "Reply with exactly: pong"}],
            "max_tokens": 16,
            "thinking": {"type": "disabled"},
        },
    )
    text = ""
    if body:
        text = (body.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        text = text.strip()
    rec["ok"] = rec["status"] == 200 and "pong" in text.lower()
    rec["reply"] = text[:120]
    return rec


def tool_smoke(client: httpx.Client, key: str) -> dict:
    tools = [
        {
            "type": "function",
            "function": {
                "name": "echo",
                "description": "Echo text back",
                "parameters": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                },
            },
        }
    ]
    messages = [{"role": "user", "content": "Call the echo tool with text 'pong-42'. Then tell me what it returned."}]
    rec, body = chat(
        client,
        key,
        {
            "model": MODEL,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "max_tokens": 128,
            "thinking": {"type": "disabled"},
        },
    )
    if not body:
        return rec
    msg = (body.get("choices") or [{}])[0].get("message", {})
    calls = msg.get("tool_calls") or []
    rec["tool_calls"] = len(calls)
    if not calls:
        rec["ok"] = False
        return rec
    call = calls[0]
    rec["tool_name"] = (call.get("function") or {}).get("name")
    messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": [call]})
    messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": json.dumps({"result": "pong-42"})})
    rec2, body2 = chat(
        client,
        key,
        {
            "model": MODEL,
            "messages": messages,
            "tools": tools,
            "max_tokens": 128,
            "thinking": {"type": "disabled"},
        },
    )
    rec["continuation"] = rec2
    final = ""
    if body2:
        final = ((body2.get("choices") or [{}])[0].get("message", {}) or {}).get("content") or ""
        final = final.strip()
    rec["final_reply"] = final[:160]
    rec["ok"] = (
        rec["status"] == 200
        and rec.get("tool_name") == "echo"
        and rec2["status"] == 200
        and "pong-42" in final
    )
    if body2:
        rec["usage"] = body2.get("usage")
    return rec


def vision_smoke(client: httpx.Client, key: str) -> dict:
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return {"provider": PROVIDER, "model": MODEL, "ok": False, "error": "Pillow is not installed"}
    img = Image.new("RGB", (160, 90), "white")
    dr = ImageDraw.Draw(img)
    dr.rectangle([8, 8, 60, 60], fill=(220, 30, 30))
    dr.text((80, 30), "42", fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    data = base64.b64encode(buf.getvalue()).decode("ascii")
    rec, body = chat(
        client,
        key,
        {
            "model": MODEL,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "What color is the square on the left and what number is shown? Answer briefly."},
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + data}},
                    ],
                }
            ],
            "max_tokens": 80,
            "thinking": {"type": "disabled"},
        },
    )
    reply = ""
    if body:
        reply = ((body.get("choices") or [{}])[0].get("message", {}) or {}).get("content") or ""
        reply = reply.strip()
    rec["reply"] = reply[:160]
    lowered = reply.lower()
    rec["ok"] = rec["status"] == 200 and "red" in lowered and "42" in reply
    return rec


def asr_smoke(client: httpx.Client, key: str, wav_path: str) -> dict:
    p = pathlib.Path(wav_path).expanduser().resolve(strict=True)
    data = p.read_bytes()
    if len(data) > 8 * 1024 * 1024:
        return {"provider": PROVIDER, "model": "asr", "ok": False, "error": "audio over 8 MiB"}
    t0 = time.perf_counter()
    r = client.post(
        f"{BASE}/tools/asr",
        headers={"Authorization": "Bearer " + key},
        files={"file": ("ptt.wav", data, "audio/wav")},
        timeout=30.0,
    )
    rec = {
        "provider": PROVIDER,
        "model": "asr",
        "status": r.status_code,
        "seconds": round(time.perf_counter() - t0, 3),
        "bytes": len(data),
    }
    if r.status_code >= 400:
        rec["ok"] = False
        rec["error"] = f"HTTP {r.status_code}"
        return rec
    try:
        text = r.json().get("text")
    except ValueError:
        text = None
    rec["ok"] = isinstance(text, str) and bool(text.strip())
    rec["text"] = (text or "").strip()[:200]
    return rec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--skip-text", action="store_true")
    ap.add_argument("--skip-tools", action="store_true")
    ap.add_argument("--skip-vision", action="store_true")
    ap.add_argument("--asr-wav", help="optional 16-bit WAV recording for one ASR request")
    args = ap.parse_args(argv)
    try:
        key = load_key()
    except Exception as exc:  # noqa: BLE001 - report the credential state only
        print(json.dumps({"ok": False, "error": str(exc), "credential": "configured" if os.environ.get("AIVELA_DEEPSEEK_KEY_FILE") else "missing"}))
        return 2
    results: dict = {}
    # One client, loopback proxy disabled; the API is reached directly.
    with httpx.Client(trust_env=False) as client:
        if not args.skip_text:
            results["text"] = text_smoke(client, key)
        if not args.skip_tools:
            results["tools"] = tool_smoke(client, key)
        if not args.skip_vision:
            results["vision"] = vision_smoke(client, key)
        if args.asr_wav:
            results["asr"] = asr_smoke(client, key, args.asr_wav)
    summary = {
        "ok": all(r.get("ok") for r in results.values()),
        "credential": "configured",
        "tests": results,
    }
    print(json.dumps(summary, ensure_ascii=True, indent=2))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
