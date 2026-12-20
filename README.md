<p align="center"><img src="assets/icon-128.png" width="88" height="88" alt="Aivela icon"></p>

# Aivela

**A Windows assistant that keeps your place.** Aivela is an open-source desktop voice-and-screen agent: it checks its target again after a window changes, follows instructions you change mid-task, and reviews saved work before resuming — with any model, local or cloud.

🌐 **Website:** <https://jihanuo.github.io/aivela/> · [简体中文](https://jihanuo.github.io/aivela/zh/)

<p align="center">
  <img src="https://img.shields.io/badge/license-MIT-2f8bfd" alt="MIT License">
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-12b8a6" alt="Windows">
  <img src="https://img.shields.io/badge/status-in%20development-38bdf8" alt="In development">
</p>

## What is Aivela?

Most AI tools wait for you to type into a chat box. Aivela works like a desktop companion instead:

- **It sees.** Screen frames and the target app's accessibility tree give it context.
- **It listens.** Hold `Ctrl+Alt+Space` to talk, or turn on Live voice for a continuous spoken conversation.
- **It acts.** It clicks, types, scrolls and drags in your real apps — in the background without moving your pointer, or with real mouse and keyboard in Drive mode.
- **It stays safe.** Dry-run is the default; risky actions ask on a countdown confirmation card that never approves itself; Private mode binds one app and fails closed; Esc twice stops everything.

The interface is a fresh, light-first teal-to-sky-blue **agent assistant dashboard**: a slim icon rail, a command bar, a current-task timeline, an answer card and an activity feed, with History and Settings as in-app views and an optional dark theme.

## Status

The website and this README share the same three-state table. Nothing is called shipped unless a build or a recording proves it.

| State | What it means | Items |
|---|---|---|
| Source preview | Public source and build scripts; no signed installer yet | App, runtime, task control, recovery, docs |
| Being verified | Covered by tests and fixtures; real-machine recordings pending | Changing requirements mid-task; reviewing unfinished work after restart |
| In development | Planned, not promised | Signed installer, multi-monitor overlays, richer drawing grammar, smoother Live loop |

Known limits: live voice needs a compatible model service; cloud providers may cost money; control coverage depends on what each app exposes through UI Automation. See the [website](https://jihanuo.github.io/aivela/) for the demo, scenarios and technical detail.

## Planned capabilities

- **Assistant dashboard** — light and dark themes, task timeline, answer card, activity feed, History and Settings views
- **Push-to-talk voice** — global shortcut with a low-level keyboard hook, WASAPI microphone capture at 24 kHz PCM16
- **Live voice** — streaming audio in both directions with transcripts and spoken replies
- **Confirmations** — always-on-top countdown card; only an explicit click approves; timeout is a denial
- **Private mode & safety** — bind one app instance, never read password fields, fail closed, Esc twice to stop
- **On-screen overlay** — transparent click-through pointer, circles, arrows, highlights and ink, excluded from captures
- **Any model** — OpenAI, Anthropic, Gemini, OpenRouter, DeepSeek, local Ollama / LM Studio, or the offline Demo
- **Keys stay local** — API keys in Windows Credential Manager, passed only to the local brain child process

## How it works

```mermaid
flowchart LR
    U["Assistant UI<br/>WebView2"] --> S["Desktop shell (Rust)<br/>tray, hooks, audio, overlay, session worker"]
    S <-->|loopback WebSocket + media frames| B["Python brain<br/>planner, safety gate, speech-to-text, Live"]
    B <--> M["Any model<br/>cloud or local"]
```

A native Rust desktop shell owns the windows, tray, global hooks, audio and overlay; it talks over a loopback WebSocket to a local Python brain that plans, checks safety and transcribes speech. The brain is started by the app with a fresh owner token and stops when the app exits.

## Runtime: the OpenCode task backend (in development)

Under `src/aivela/runtime/opencode/` Aivela is adding the backend that runs long, multi-step tasks: it starts one loopback-only `opencode serve` child with an instance-level random password, an isolated working/config/data directory and an allowlisted environment; talks to the pinned OpenCode **1.19.6** `/api` surface (the verified contract is in `src/aivela/runtime/opencode/API_CONTRACT.md`); and exposes one task interface — `submit`, `status`, `steer`, `interrupt`, `resume`, `events` — where one task maps to one OpenCode session, `submit` returns as soon as the prompt is admitted, and `resume` is a local adapter that reads history before it continues.

The module is fully testable offline (`tests/aivela/`, no network, no desktop action):

```powershell
python -m pytest -q tests/aivela
```

To also run the one lifecycle test against the real pinned binary, point `AIVELA_OPENCODE_BIN` at it. This backend is not wired into the desktop app yet; the native planner stays the default.

## Open source and attribution

Aivela is released under the **MIT License** (see [LICENSE](LICENSE)). It grows out of open-source work on the Freefall Windows desktop agent ([`jihanuo/freefall-windows`](https://github.com/jihanuo/freefall-windows), MIT) and its upstream project [`walidboulanouar/freefall`](https://github.com/walidboulanouar/freefall) (MIT). We are grateful to those projects and their contributors.

**Source baseline.** This repository imported the complete Freefall Windows source tree in commit `b04696382cfbc68164f34131794c000589c437a7` from the `main` branch of `jihanuo/freefall-windows`, as a merge that keeps the upstream history. The source SHA, every conflict decision and the remaining product-identity work are recorded in [docs/freefall-base.md](docs/freefall-base.md); third-party notices are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

**Not an official Freefall product.** Aivela is an independent open-source project maintained by its own contributors. It is not affiliated with, endorsed by, or released by the Freefall project or its upstream author, and it speaks only for itself.
